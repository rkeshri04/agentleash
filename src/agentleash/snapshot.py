"""Read repository files as they appear on the "new" side of a diff."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from agentleash.diff_parser import MODES
from agentleash.git import GitError, run_git

_WORKING_TREE = ("unstaged", "worktree")


@dataclass(frozen=True, slots=True)
class Snapshot:
    """The index (staged), HEAD (base) or working tree (other modes) of a repository."""

    root: Path
    mode: str

    def read(self, path: str) -> str:
        """Return the text of a file given relative to the repository root."""
        if self.mode in _WORKING_TREE:
            try:
                data = (self.root / path).read_bytes()
            except OSError as error:
                raise GitError(f"cannot read {path}: {error}") from error
        else:
            revision = ":0" if self.mode == "staged" else "HEAD"
            result = run_git(["git", "cat-file", "blob", f"{revision}:{path}"], self.root)
            if result.returncode != 0:
                raise GitError(f"cannot read {path} from git")
            data = result.stdout
        return data.decode("utf-8-sig", errors="replace")

    def grep(
        self, needles: Iterable[str], pathspecs: Iterable[str]
    ) -> list[tuple[str, str]]:
        """Return (path, line) for lines containing any needle, ignoring case."""
        args = ["git", "-c", "grep.lineNumber=false", "-c", "grep.column=false", "grep"]
        args += ["--null", "--no-color", "--no-textconv", "--no-recurse-submodules"]
        args += ["-I", "--ignore-case", "--fixed-strings"]
        if self.mode == "staged":
            args.append("--cached")
        elif self.mode in _WORKING_TREE:
            args.append("--untracked")  # A new, not yet added file may use it.
        for needle in sorted(needles):
            args += ["-e", needle]
        if self.mode == "base":
            args.append("HEAD")
        args += ["--", *pathspecs]

        result = run_git(args, self.root)
        if result.returncode == 1:  # No matches.
            return []
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            raise GitError(f"git grep failed: {detail}")

        matches = []
        for record in result.stdout.decode("utf-8", errors="replace").split("\n"):
            path, separator, line = record.partition("\0")
            if separator:
                if self.mode == "base":
                    path = path.removeprefix("HEAD:")
                matches.append((path, line))
        return matches


def open_snapshot(
    mode: str = "staged", *, cwd: str | os.PathLike[str] | None = None
) -> Snapshot:
    """Locate the repository containing cwd and return its snapshot for a mode."""
    if mode not in MODES:
        raise ValueError(f"unknown diff mode: {mode!r}")
    result = run_git(["git", "rev-parse", "--show-toplevel"], cwd)
    if result.returncode != 0:
        raise GitError("not inside a git working tree")
    return Snapshot(Path(os.fsdecode(result.stdout.rstrip(b"\r\n"))), mode)
