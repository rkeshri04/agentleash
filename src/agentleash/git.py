"""Run git commands and locate the files git uses."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

# An uncommented line of a hook script that runs the check.
RUNS_CHECK = re.compile(rb"^[^#\n]*\bagentleash\s+check\b", re.MULTILINE)


class GitError(Exception):
    """Git failed or its output was unusable. The CLI maps this to exit code 2."""


def run_git(
    args: list[str],
    cwd: str | os.PathLike[str] | None,
    *,
    index: str | None = None,
    stdin: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run a git command and return its result, whatever its exit status."""
    # GIT_DIFF_OPTS can override the context size. Everything else is inherited,
    # notably GIT_INDEX_FILE, which git sets while running pre-commit hooks.
    env = {k: v for k, v in os.environ.items() if k != "GIT_DIFF_OPTS"}
    if index is not None:
        env["GIT_INDEX_FILE"] = index
    try:
        return subprocess.run(args, cwd=cwd, env=env, input=stdin, capture_output=True)
    except OSError as error:
        if cwd is not None and not os.path.isdir(cwd):
            raise GitError(f"not a directory: {os.fspath(cwd)}") from error
        raise GitError(f"could not run git: {error}") from error


def git_path(root: Path, *query: str) -> str:
    """Return the path that git rev-parse reports for a query."""
    result = run_git(["git", "rev-parse", *query], root)
    if result.returncode != 0:
        raise GitError(f"git rev-parse {' '.join(query)} failed")
    return os.fsdecode(result.stdout.rstrip(b"\r\n"))


def pre_commit_path(root: Path) -> Path:
    """Return the pre-commit script a person would edit in this repository."""
    hooks = root / git_path(root, "--git-path", "hooks")
    # Husky regenerates .husky/_, which hands over to the script one level up.
    if hooks.name == "_" and hooks.parent.name == ".husky":
        hooks = hooks.parent
    return hooks / "pre-commit"


def commit_runs_check(root: Path) -> bool:
    """Whether committing in this repository would run agentleash."""
    # The pre-commit framework runs hooks from its own config, not from a script.
    framework = root / ".pre-commit-config.yaml"
    if framework.is_file() and b"agentleash" in framework.read_bytes():
        return True
    hook = pre_commit_path(root)
    if not hook.is_file() or not RUNS_CHECK.search(hook.read_bytes()):
        return False
    # Git skips a hook that is not executable. Husky runs its scripts with sh.
    return hook.parent.name == ".husky" or os.access(hook, os.X_OK)
