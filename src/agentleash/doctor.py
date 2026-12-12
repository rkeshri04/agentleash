"""Check that agentleash is installed, configured and wired into commits."""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from agentleash.config import CONFIG_FILE, RULES, ConfigError, load_config
from agentleash.git import (
    RUNS_CHECK,
    commit_runs_check,
    hook_managers,
    pre_commit_path,
    run_git,
)
from agentleash.install import SETTINGS_FILE, missing_claude_hooks
from agentleash.snapshot import open_snapshot

_INSTALL = "`pipx install agentleash-cli` or `uv tool install agentleash-cli`"


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    ok: bool
    detail: str
    fix: str = ""


def run_doctor(cwd: str | os.PathLike[str] | None = None) -> tuple[Path, list[Check]]:
    """Return the repository root and one result per check; GitError outside a repository."""
    root = open_snapshot(cwd=cwd).root
    checks = [
        _git(root),
        _python(),
        _command(),
        _config(root),
        _pre_commit(root),
        _claude_hooks(root),
    ]
    return root, checks


def _git(root: Path) -> Check:
    version = run_git(["git", "--version"], root).stdout.decode(errors="replace").strip()
    return Check("git", True, version or "found")


def _python() -> Check:
    version = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info < (3, 10):
        return Check("python", False, f"{version} is too old", "install Python 3.10 or newer")
    return Check("python", True, version)


def _command() -> Check:
    found = shutil.which("agentleash")
    if found:
        return Check("command", True, f"agentleash is on PATH ({found})")
    return Check(
        "command",
        False,
        "agentleash is not on PATH, and the hooks call it by name",
        f"install it with {_INSTALL}, then open a new terminal",
    )


def _config(root: Path) -> Check:
    if not os.path.lexists(root / CONFIG_FILE):
        return Check("config", False, f"{CONFIG_FILE} does not exist", "run `agentleash init`")
    try:
        config = load_config(root)
    except ConfigError as error:
        return Check("config", False, str(error), f"edit {CONFIG_FILE}")
    levels = ", ".join(f"{rule} {config.rules[rule]}" for rule in RULES)
    return Check("config", True, f"{CONFIG_FILE}: {levels}")


def _pre_commit(root: Path) -> Check:
    if commit_runs_check(root):
        return Check("pre-commit", True, "commits run the check")

    managers = hook_managers(root)
    if managers:
        manager, config = managers[0]
        return Check(
            "pre-commit",
            False,
            f"{manager} runs your commit hook and {config} does not mention agentleash",
            "run `agentleash init` and add the lines it prints",
        )

    hook = pre_commit_path(root)
    shown = hook.relative_to(root) if hook.is_relative_to(root) else hook
    if hook.is_file() and RUNS_CHECK.search(hook.read_bytes()):
        return Check(
            "pre-commit",
            False,
            f"{shown} runs the check but is not executable, so git skips it",
            f"run `chmod +x {shown}`",
        )
    return Check("pre-commit", False, "no commit hook runs the check", "run `agentleash init`")


def _claude_hooks(root: Path) -> Check:
    try:
        missing = missing_claude_hooks(root)
    except (ValueError, OSError) as error:
        return Check("claude-hooks", False, f"{SETTINGS_FILE}: {error}", f"fix {SETTINGS_FILE} by hand")
    if missing:
        return Check(
            "claude-hooks",
            False,
            f"{SETTINGS_FILE} is missing the {', '.join(missing)} hook(s)",
            "run `agentleash init`",
        )
    return Check("claude-hooks", True, "stop, pre-bash and pre-edit hooks are set up")
