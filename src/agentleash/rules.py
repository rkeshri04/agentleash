"""Apply the budget, deleted and deps guardrails to a parsed diff."""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase

from agentleash.config import (
    ALLOW_VARIABLE,
    OFF,
    RULES,
    WARN,
    Config,
    load_config,
    parse_allow,
)
from agentleash.diff_parser import DiffLine, FileDiff, get_diff
from agentleash.manifests import (
    Ecosystem,
    ManifestError,
    declared_dependencies,
    ecosystem_for,
    matches_any,
    normalize,
)
from agentleash.snapshot import Snapshot, open_snapshot

_LISTED = 3  # Examples quoted per message, to keep diagnostics short.


@dataclass(frozen=True, slots=True)
class Violation:
    """One broken guardrail.

    The file and line are None when the whole diff is at fault. For the deleted
    rule the line number refers to the old version of the file.
    """

    rule: str
    file: str | None
    line: int | None
    message: str


@dataclass(frozen=True, slots=True)
class Report:
    violations: tuple[Violation, ...]  # Only these fail the check.
    bypassed: tuple[str, ...]  # Rules skipped by AGENTLEASH_ALLOW.
    warnings: tuple[Violation, ...] = ()
    disabled: tuple[str, ...] = ()  # Rules the config turns off.


def run_rules(
    files: Sequence[FileDiff],
    snapshot: Snapshot,
    config: Config = Config(),
    allowed: frozenset[str] = frozenset(),
) -> Report:
    """Run every rule that is on and not bypassed, and sort what they find."""
    checks = {
        "budget": lambda: check_budget(files, config),
        "deleted": lambda: check_deleted(files),
        "deps": lambda: check_deps(files, snapshot, config),
    }
    violations: list[Violation] = []
    warnings: list[Violation] = []
    for rule in RULES:
        level = config.rules[rule]
        if rule not in allowed and level != OFF:
            (warnings if level == WARN else violations).extend(checks[rule]())
    return Report(
        tuple(violations),
        tuple(r for r in RULES if r in allowed),
        tuple(warnings),
        tuple(r for r in RULES if config.rules[r] == OFF),
    )


def check_repository(
    mode: str = "staged",
    *,
    base: str | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> tuple[Report, list[FileDiff]]:
    """Check one diff of a repository, honoring its config and AGENTLEASH_ALLOW."""
    snapshot = open_snapshot(mode, cwd=cwd)
    config = load_config(snapshot.root)
    allowed = parse_allow(os.environ.get(ALLOW_VARIABLE))
    files = get_diff(mode, base=base, cwd=cwd)
    return run_rules(files, snapshot, config, allowed), files


# budget


def check_budget(files: Sequence[FileDiff], config: Config) -> list[Violation]:
    """Cap the number of changed lines and of newly created files."""
    files = [f for f in files if not outside_budget(f, config.budget_ignore)]
    violations = []
    added = sum(len(f.added) for f in files)
    removed = sum(len(f.removed) for f in files)
    if added + removed > config.max_lines:
        sizes = sorted(
            ((len(f.added) + len(f.removed), f.path) for f in files),
            key=lambda item: (-item[0], item[1]),
        )
        largest = _listing([f"{path} ({size})" for size, path in sizes])
        violations.append(
            Violation(
                "budget",
                None,
                None,
                f"{added + removed} lines changed (+{added} -{removed}), "
                f"limit is {config.max_lines} (max_lines); largest: {largest}",
            )
        )

    new = [f.path for f in files if f.is_new]
    if len(new) > config.max_new_files:
        violations.append(
            Violation(
                "budget",
                None,
                None,
                f"{len(new)} new files, limit is {config.max_new_files} "
                f"(max_new_files): {_listing(new)}",
            )
        )
    return violations


def outside_budget(file: FileDiff, patterns: Sequence[str]) -> bool:
    """Whether budget_ignore patterns leave a file out of the budget."""
    # Both ends of a rename must match, so that moving code into an ignored folder
    # does not hide edits made to it on the way.
    return all(
        any(
            # "*" also crosses "/", and "docs/" is read as everything under docs.
            fnmatchcase(path, f"{pattern}*" if pattern.endswith("/") else pattern)
            for pattern in patterns
        )
        for path in (file.path, file.old_path or file.path)
    )


# deleted

_PYTHON_SUFFIXES = (".py", ".pyi")
_JS_SUFFIXES = (
    ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte",
)
_OTHER_SUFFIXES = (".java", ".kt", ".cs", ".php", ".scala", ".swift")

_STRING = r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"""
_PYTHON_NOISE = re.compile(rf"({_STRING})|#.*")
_C_NOISE = re.compile(rf"({_STRING})|//.*|/\*.*?(?:\*/|$)")

_ASSERT_CALL = r"\b(?:assert\w*|expect)(?:\.\w+)*\s*(?:<[^<>()]*>)?\(|\bpytest\.raises\b"
_PYTHON_ASSERTION = re.compile(rf"(?:^|[:;])\s*assert\b(?!\s*=)|{_ASSERT_CALL}")
_C_ASSERTION = re.compile(_ASSERT_CALL)
_PYTHON_HANDLER = re.compile(r"^\s*except\b")
_C_HANDLER = re.compile(r"\bcatch\s*[({]")

_PYTHON_DEFINITION = re.compile(r"(?:async\s+def|def|class)\s+(\w+)")
_PYTHON_ASSIGNMENT = re.compile(r"(\w+)\s*(?::[^=]*)?=(?!=)")
_PYTHON_REEXPORT = re.compile(r"from\s+[\w.]+\s+import\s+(.+)")
_JS_EXPORT = (
    r"export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
    r"(?:{kinds})(?:\s*\*\s*|\s+)([A-Za-z_$][\w$]*)"
)
_JS_DEFINITION = re.compile(
    _JS_EXPORT.format(kinds=r"function|(?:abstract\s+)?class|const(?!\s+enum\b)")
)
_JS_BINDING = re.compile(
    _JS_EXPORT.format(kinds=r"function|(?:abstract\s+)?class|const|let|var")
)
_JS_EXPORT_LIST = re.compile(r"export\s*\{([^}]*)\}")


def check_deleted(files: Sequence[FileDiff]) -> list[Violation]:
    """Flag removed assertions, error handlers and top-level definitions."""
    violations = []
    for file in files:
        old_path = file.old_path or file.path
        python = old_path.endswith(_PYTHON_SUFFIXES)
        for label, keyword, find in (
            ("test check", "assert" if python else "assert/expect", _assertion_pattern),
            (
                "error handling block",
                "except" if python else "catch",
                _handler_pattern,
            ),
        ):
            old, new = find(old_path), find(file.path)
            if violation := _net_removal(file, label, keyword, old, new):
                violations.append(violation)
        if violation := _removed_definitions(file):
            violations.append(violation)
    return violations


def _assertion_pattern(path: str) -> re.Pattern[str] | None:
    if path.endswith(_PYTHON_SUFFIXES):
        return _PYTHON_ASSERTION
    if path.endswith(_JS_SUFFIXES + _OTHER_SUFFIXES):
        return _C_ASSERTION
    return None


def _handler_pattern(path: str) -> re.Pattern[str] | None:
    if path.endswith(_PYTHON_SUFFIXES):
        return _PYTHON_HANDLER
    if path.endswith(_JS_SUFFIXES + _OTHER_SUFFIXES):
        return _C_HANDLER
    return None


def _code(line: str, path: str) -> str:
    """Blank out strings and comments so that only real code can match."""
    if path.endswith(_PYTHON_SUFFIXES):
        return _PYTHON_NOISE.sub(lambda m: '""' if m[1] else "", line)
    if line.lstrip().startswith("*"):  # Inside a block comment.
        return ""
    return _C_NOISE.sub(lambda m: '""' if m[1] else "", line)


def _net_removal(
    file: FileDiff,
    label: str,
    keyword: str,
    old_pattern: re.Pattern[str] | None,
    new_pattern: re.Pattern[str] | None,
) -> Violation | None:
    """Report a file that ends up with fewer matches than it started with.

    Comparing counts lets an edited or re-indented line pass.
    """
    if old_pattern is None:
        return None
    old_path = file.old_path or file.path
    removed = [l for l in file.removed if old_pattern.search(_code(l.content, old_path))]
    added = [
        l
        for l in file.added
        if new_pattern and new_pattern.search(_code(l.content, file.path))
    ]
    lost = len(removed) - len(added)
    if lost <= 0:
        return None

    # Quote the lines that did not simply move.
    kept = Counter(line.content.strip() for line in added)
    gone: list[DiffLine] = []
    for line in removed:
        if kept[line.content.strip()]:
            kept[line.content.strip()] -= 1
        else:
            gone.append(line)

    examples = _listing([f"line {l.number} `{l.content.strip()}`" for l in gone])
    replaced = f" ({len(removed)} removed, {len(added)} added)" if added else ""
    return Violation(
        "deleted",
        file.path,
        gone[0].number,
        f"removed {_plural(lost, label)} ({keyword}): {examples}{replaced}",
    )


def _removed_definitions(file: FileDiff) -> Violation | None:
    old_path = file.old_path or file.path
    if old_path.endswith(_PYTHON_SUFFIXES):
        pattern = _PYTHON_DEFINITION
    elif old_path.endswith(_JS_SUFFIXES):
        pattern = _JS_DEFINITION
    else:
        return None

    # match() anchors at column 0, which is what makes a definition top-level.
    removed: dict[str, int] = {}
    for line in file.removed:
        if match := pattern.match(line.content):
            removed.setdefault(match[1], line.number)
    if not removed:
        return None
    for name in _bound_names(file):
        removed.pop(name, None)
    if not removed:
        return None

    examples = _listing([f"{name} (line {number})" for name, number in removed.items()])
    if old_path.endswith(_PYTHON_SUFFIXES):
        kind = "function or class" if len(removed) == 1 else "functions or classes"
    else:
        kind = "export" if len(removed) == 1 else "exports"
    return Violation(
        "deleted",
        file.path,
        next(iter(removed.values())),
        f"removed {kind}: {examples}",
    )


def _bound_names(file: FileDiff) -> Iterable[str]:
    """Yield the top-level names that the added lines define or re-export."""
    if file.path.endswith(_PYTHON_SUFFIXES):
        for line in file.added:
            for pattern in (_PYTHON_DEFINITION, _PYTHON_ASSIGNMENT):
                if match := pattern.match(line.content):
                    yield match[1]
            if match := _PYTHON_REEXPORT.match(line.content):
                for item in match[1].partition("#")[0].strip(" ()\\").split(","):
                    if words := item.split():
                        yield words[-1]
    elif file.path.endswith(_JS_SUFFIXES):
        for line in file.added:
            if match := _JS_BINDING.match(line.content):
                yield match[1]
            if match := _JS_EXPORT_LIST.match(line.content):
                for item in match[1].split(","):
                    if words := item.split():
                        yield words[-1]


# deps


def check_deps(
    files: Sequence[FileDiff], snapshot: Snapshot, config: Config
) -> list[Violation]:
    """Flag newly declared packages that no source file imports."""
    violations = []
    added: dict[Ecosystem, list[tuple[FileDiff, str]]] = {}
    for file in files:
        ecosystem = ecosystem_for(file.path)
        if ecosystem is None or file.is_deleted or not file.added:
            continue
        try:
            names = _new_dependencies(file, snapshot.read(file.path))
        except ManifestError as error:
            violations.append(
                Violation("deps", file.path, None, f"cannot check dependencies: {error}")
            )
            continue
        for name in names:
            if not matches_any(name, ecosystem.tools + config.ignore_deps):
                added.setdefault(ecosystem, []).append((file, name))

    # One search per ecosystem, and none at all for diffs without new packages.
    for ecosystem, entries in added.items():
        unused = ecosystem.unused({name for _, name in entries}, snapshot)
        violations += [
            Violation(
                "deps",
                file.path,
                _declaring_line(file, name),
                f"added package `{name}`, but no code uses it",
            )
            for file, name in entries
            if name in unused
        ]
    return violations


def _new_dependencies(file: FileDiff, new_text: str) -> list[str]:
    """Return names declared now but not before, so version bumps do not count."""
    new_names = declared_dependencies(file.path, new_text)
    old_path = file.old_path or file.path
    before = set()
    if not file.is_new and ecosystem_for(old_path):
        before = {
            normalize(name)
            for name in declared_dependencies(old_path, _old_text(file, new_text))
        }
    return sorted(name for name in new_names if normalize(name) not in before)


def _old_text(file: FileDiff, new_text: str) -> str:
    """Rebuild the previous content by reversing a zero-context diff."""
    lines = new_text.removesuffix("\n").split("\n") if new_text else []
    added = {line.number for line in file.added}
    removed = {line.number: line.content for line in file.removed}
    unchanged = (
        text.removesuffix("\r")
        for number, text in enumerate(lines, 1)
        if number not in added
    )
    total = len(lines) - len(added) + len(removed)
    text = "\n".join(
        removed[number] if number in removed else next(unchanged, "")
        for number in range(1, total + 1)
    )
    return text.removeprefix("\ufeff")  # The diff keeps the mark; reading drops it.


def _declaring_line(file: FileDiff, name: str) -> int | None:
    pattern = re.compile(rf"(?<![\w@./-]){re.escape(name)}(?![\w.-])")
    return next((l.number for l in file.added if pattern.search(l.content)), None)


def _listing(items: Sequence[str]) -> str:
    hidden = len(items) - _LISTED
    suffix = f", and {hidden} more" if hidden > 0 else ""
    return ", ".join(items[:_LISTED]) + suffix


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"
