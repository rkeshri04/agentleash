"""Run git commands for the rest of the package."""

from __future__ import annotations

import os
import subprocess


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
