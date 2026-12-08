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

from diffguard.claude_hooks import PRE_BASH_COMMAND, STOP_COMMAND
from diffguard.config import CONFIG_FILE, Config, ConfigError, load_config
from diffguard.diff_parser import GitError, run_git
from diffguard.snapshot import open_snapshot

CREATED = "created"
UPDATED = "updated"
UNCHANGED = "unchanged"
FAILED = "failed"

SETTINGS_FILE = ".claude/settings.json"
PRE_COMMIT_BLOCK = (
    b"# >>> diffguard >>>\n"
    b"diffguard check --staged || exit $?\n"
    b"# <<< diffguard <<<\n"
)

_INSTALLED = re.compile(rb"^[^#\n]*\bdiffguard\s+check\b", re.MULTILINE)
_SHELL_SHEBANG = re.compile(
    rb"#![ \t]*(?:\S*/)?(?:env[ \t]+(?:-S[ \t]+)?)?(?:ba|da|k|z|a)?sh(?:\s|$)"
)
_STACK_MARKERS = {
    "Python": ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"),
    "JavaScript": ("package.json",),
    "TypeScript": ("tsconfig.json",),
}
_CLAUDE_HOOKS = (
    ("Stop", STOP_COMMAND, {}, 60),
    ("PreToolUse", PRE_BASH_COMMAND, {"matcher": "Bash"}, 10),
)


@dataclass(frozen=True, slots=True)
class Step:
    """What happened to one file. The detail explains a change or a failure."""

    status: str
    path: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class InitResult:
    root: Path
    stacks: tuple[str, ...]
    steps: tuple[Step, ...]


class _Refused(Exception):
    """A file cannot be changed safely."""


def init_repository(cwd: str | os.PathLike[str] | None = None) -> InitResult:
    """Set up diffguard in the repository containing cwd, keeping what exists."""
    root = open_snapshot(cwd=cwd).root
    hook = _pre_commit_path(root)
    steps = (
        _attempt(CONFIG_FILE, lambda: _write_config(root)),
        _attempt(_display(hook, root), lambda: _install_pre_commit(root, hook)),
        _attempt(SETTINGS_FILE, lambda: _merge_settings(root)),
    )
    return InitResult(root, detect_stacks(root), steps)


def detect_stacks(root: Path) -> tuple[str, ...]:
    """Name the languages whose project files sit at the repository root."""
    return tuple(
        stack
        for stack, markers in _STACK_MARKERS.items()
        if any((root / marker).is_file() for marker in markers)
    )


def _attempt(path: str, action: Callable[[], tuple[str, str]]) -> Step:
    # One unusable file must not stop the other two from being installed.
    try:
        status, detail = action()
    except (_Refused, ConfigError, GitError, OSError, ValueError) as error:
        return Step(FAILED, path, str(error))
    return Step(status, path, detail)


def _write_config(root: Path) -> tuple[str, str]:
    path = root / CONFIG_FILE
    if os.path.lexists(path):
        load_config(root)  # Report a broken file now, not at the next commit.
        return UNCHANGED, ""
    _write(path, _to_json(asdict(Config())))
    return CREATED, ""


def _pre_commit_path(root: Path) -> Path:
    hooks = root / _git_path(root, "--git-path", "hooks")
    # Husky regenerates .husky/_, which hands over to the script one level up.
    if hooks.name == "_" and hooks.parent.name == ".husky":
        hooks = hooks.parent
    return hooks / "pre-commit"


def _install_pre_commit(root: Path, path: Path) -> tuple[str, str]:
    command = "diffguard check --staged"
    common = root / _git_path(root, "--git-common-dir")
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

    if _INSTALLED.search(existing):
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


def _merge_settings(root: Path) -> tuple[str, str]:
    # Resolved, so that replacing the file keeps a symlink pointing at it.
    path = (root / SETTINGS_FILE).resolve()
    if not _is_within(path, root):
        raise _Refused("resolves to a file outside this repository")

    existed = path.exists()
    text = path.read_text(encoding="utf-8-sig") if existed else ""
    try:
        settings = (
            json.loads(text, object_pairs_hook=_unique_keys) if text.strip() else {}
        )
    except json.JSONDecodeError as error:
        raise _Refused(f"is not valid JSON, left untouched: {error}") from error
    if not isinstance(settings, dict):
        raise _Refused("does not contain a JSON object, left untouched")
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
    return (UPDATED if existed else CREATED), f"{' and '.join(added)} hooks"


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


def _git_path(root: Path, *query: str) -> str:
    result = run_git(["git", "rev-parse", *query], root)
    if result.returncode != 0:
        raise GitError(f"git rev-parse {' '.join(query)} failed")
    return os.fsdecode(result.stdout.rstrip(b"\r\n"))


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
