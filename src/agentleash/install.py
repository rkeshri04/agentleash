"""Install the config file, the git pre-commit hook and the Claude Code hooks."""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from agentleash.claude_hooks import PRE_BASH_COMMAND, PRE_EDIT_COMMAND, STOP_COMMAND
from agentleash.config import CONFIG_FILE, Config, ConfigError, load_config
from agentleash.git import (
    RUNS_CHECK,
    GitError,
    git_path,
    hook_managers,
    pre_commit_path,
    script_runs_check,
)
from agentleash.snapshot import open_snapshot

CREATED = "created"
UPDATED = "updated"
UNCHANGED = "unchanged"
FAILED = "failed"
MANUAL = "manual"  # Needs an edit only the user can make; the snippet says which.

SETTINGS_FILE = ".claude/settings.json"
PRE_COMMIT_BLOCK = (
    b"# >>> agentleash >>>\n"
    b"agentleash check --staged || exit $?\n"
    b"# <<< agentleash <<<\n"
)

_SHELL_SHEBANG = re.compile(
    rb"#![ \t]*(?:\S*/)?(?:env[ \t]+(?:-S[ \t]+)?)?(?:ba|da|k|z|a)?sh(?:\s|$)"
)
_CHECK_COMMAND = "agentleash check --staged"
_PRE_COMMIT_SNIPPET = f"""\
- repo: local
  hooks:
    - id: agentleash
      name: agentleash
      entry: {_CHECK_COMMAND}
      language: system
      pass_filenames: false
      always_run: true"""
_LEFTHOOK_SNIPPETS = {
    ".yml": f"pre-commit:\n  commands:\n    agentleash:\n      run: {_CHECK_COMMAND}",
    ".toml": f'[pre-commit.commands.agentleash]\nrun = "{_CHECK_COMMAND}"',
    ".json": f'{{"pre-commit": {{"commands": {{"agentleash": {{"run": "{_CHECK_COMMAND}"}}}}}}}}',
}
_LEFTHOOK_SNIPPETS[".yaml"] = _LEFTHOOK_SNIPPETS[".yml"]
_STACK_MARKERS = {
    "Python": ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"),
    "JavaScript": ("package.json",),
    "TypeScript": ("tsconfig.json",),
}
_CLAUDE_HOOKS = (
    ("Stop", STOP_COMMAND, {}, 60),
    ("PreToolUse", PRE_BASH_COMMAND, {"matcher": "Bash"}, 10),
    ("PreToolUse", PRE_EDIT_COMMAND, {"matcher": "Edit|Write|NotebookEdit"}, 10),
)


@dataclass(frozen=True, slots=True)
class Step:
    """What happened to one file. The detail explains a change or a failure."""

    status: str
    path: str
    detail: str = ""
    snippet: str = ""  # Text for the user to add by hand, for the manual status.


@dataclass(frozen=True, slots=True)
class InitResult:
    root: Path
    stacks: tuple[str, ...]
    steps: tuple[Step, ...]


class _Refused(ValueError):
    """A file cannot be changed safely."""


def init_repository(cwd: str | os.PathLike[str] | None = None) -> InitResult:
    """Set up agentleash in the repository containing cwd, keeping what exists."""
    root = open_snapshot(cwd=cwd).root
    hook = pre_commit_path(root)
    managers = hook_managers(root)
    if managers:
        commit_steps = tuple(
            _attempt(config, lambda m=manager, c=config: _hand_to_manager(root, m, c))
            for manager, config in managers
        )
    else:
        commit_steps = (
            _attempt(_display(hook, root), lambda: _install_pre_commit(root, hook)),
        )
    steps = (
        _attempt(CONFIG_FILE, lambda: _write_config(root)),
        *commit_steps,
        _attempt(SETTINGS_FILE, lambda: _merge_settings(root)),
    )
    return InitResult(root, detect_stacks(root), steps)


def missing_claude_hooks(root: Path) -> list[str]:
    """Name the agentleash hooks that .claude/settings.json lacks; ValueError if it is unusable."""
    path = (root / SETTINGS_FILE).resolve()
    hooks = _load_settings(path).get("hooks", {})
    if not isinstance(hooks, dict):
        raise _Refused('"hooks" is not an object')
    missing = []
    for event, command, _, _ in _CLAUDE_HOOKS:
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise _Refused(f'"hooks.{event}" is not a list')
        if not _runs(groups, command):
            missing.append(command.rsplit(" ", 1)[-1])
    return missing


def detect_stacks(root: Path) -> tuple[str, ...]:
    """Name the languages whose project files sit at the repository root."""
    return tuple(
        stack
        for stack, markers in _STACK_MARKERS.items()
        if any((root / marker).is_file() for marker in markers)
    )


def _attempt(path: str, action: Callable[[], tuple[str, ...]]) -> Step:
    # One unusable file must not stop the other two from being installed.
    try:
        status, detail, *snippet = action()
    except (ConfigError, GitError, OSError, ValueError) as error:
        return Step(FAILED, path, str(error))
    return Step(status, path, detail, *snippet)


def _write_config(root: Path) -> tuple[str, str]:
    path = root / CONFIG_FILE
    if os.path.lexists(path):
        load_config(root)  # Report a broken file now, not at the next commit.
        return UNCHANGED, ""
    _write(path, _to_json(asdict(Config())))
    return CREATED, ""


def _hand_to_manager(root: Path, manager: str, config: str) -> tuple[str, str, str]:
    # The manager regenerates the git hook, so an edit there would be lost. The
    # manager's own config is not rewritten either: merging into a user's YAML,
    # TOML or JSON without a parser risks breaking it, so the user gets the lines.
    if b"agentleash" in (root / config).read_bytes() or script_runs_check(root):
        return UNCHANGED, "", ""
    if manager == "pre-commit":
        where = "under `repos:`"
        snippet = _PRE_COMMIT_SNIPPET
    else:
        where = "merging with any pre-commit section, then run `lefthook install`"
        snippet = _LEFTHOOK_SNIPPETS[Path(config).suffix]
    return MANUAL, f"{manager} runs your commit hook; add this to {config}, {where}", snippet


def _install_pre_commit(root: Path, path: Path) -> tuple[str, str]:
    command = _CHECK_COMMAND
    common = root / git_path(root, "--git-common-dir")
    if not _is_within(path.parent, root, common):
        raise _Refused(
            "the hooks directory is outside this repository (core.hooksPath), so "
            f"other repositories may share it; add `{command}` yourself if wanted"
        )
    if path.is_symlink():
        raise _Refused(f"is a symlink; add `{command}` to its target yourself")

    husky = path.parent.name == ".husky"  # Husky runs it with sh, executable or not.
    existing = path.read_bytes() if path.exists() else None

    if existing is None or not existing.strip():
        _write(path, b"#!/bin/sh\n" + PRE_COMMIT_BLOCK)
        _make_executable(path)
        return (CREATED if existing is None else UPDATED), ""

    if RUNS_CHECK.search(existing):
        if husky or os.access(path, os.X_OK):
            return UNCHANGED, ""
        _make_executable(path)
        return UPDATED, "made executable; git was ignoring it"

    first, newline, rest = existing.partition(b"\n")
    if first.startswith(b"#!"):
        if not _SHELL_SHEBANG.match(first):
            raise _Refused(f"is not a shell script; make it run `{command}` yourself")
        head, body = first + b"\n", rest
    elif husky:
        head, body = b"", existing
    else:
        raise _Refused(f"has no shebang line; make it run `{command}` yourself")

    detail = "runs before your existing hook"
    if not husky and not os.access(path, os.X_OK):
        detail += "; made executable, so that hook now runs too"
    # At the top, because a script that ends in exit or exec never reaches its end.
    _write(path, head + PRE_COMMIT_BLOCK + body)
    if not husky:
        _make_executable(path)
    return UPDATED, detail


def _load_settings(path: Path) -> dict:
    text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    try:
        settings = (
            json.loads(text, object_pairs_hook=_unique_keys) if text.strip() else {}
        )
    except json.JSONDecodeError as error:
        raise _Refused(f"is not valid JSON, left untouched: {error}") from error
    if not isinstance(settings, dict):
        raise _Refused("does not contain a JSON object, left untouched")
    return settings


def _merge_settings(root: Path) -> tuple[str, str]:
    # Resolved, so that replacing the file keeps a symlink pointing at it.
    path = (root / SETTINGS_FILE).resolve()
    if not _is_within(path, root):
        raise _Refused("resolves to a file outside this repository")

    existed = path.exists()
    settings = _load_settings(path)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise _Refused('"hooks" is not an object, left untouched')

    added = []
    for event, command, matcher, timeout in _CLAUDE_HOOKS:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise _Refused(f'"hooks.{event}" is not a list, left untouched')
        if not _runs(groups, command):
            handler = {"type": "command", "command": command, "timeout": timeout}
            groups.append({**matcher, "hooks": [handler]})
            added.append(event)

    if not added:
        return UNCHANGED, ""
    _write(path, _to_json(settings))
    return (UPDATED if existed else CREATED), f"{' and '.join(dict.fromkeys(added))} hooks"


def _runs(groups: list, command: str) -> bool:
    for group in groups:
        handlers = group.get("hooks") if isinstance(group, dict) else None
        for handler in handlers if isinstance(handlers, list) else []:
            if isinstance(handler, dict) and command in str(handler.get("command")):
                return True
    return False


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    # json keeps only the last duplicate, so rewriting would drop the others.
    result = dict(pairs)
    if len(result) != len(pairs):
        raise _Refused("has duplicate keys, left untouched")
    return result


def _is_within(path: Path, *parents: Path) -> bool:
    resolved = path.resolve()
    return any(resolved.is_relative_to(parent.resolve()) for parent in parents)


def _display(path: Path, root: Path) -> str:
    return str(path.relative_to(root) if path.is_relative_to(root) else path)


def _to_json(value: object) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _write(path: Path, data: bytes) -> None:
    """Replace a file in one step, keeping the permissions it already has."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask

    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _make_executable(path: Path) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    path.chmod(mode | stat.S_IXUSR | (mode & 0o044) >> 2)
