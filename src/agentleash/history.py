"""Measure past commits the way the budget rule would."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from agentleash.diff_parser import FileDiff
from agentleash.git import run_git
from agentleash.rules import outside_budget

RECENT_COMMITS = 100


def commit_sizes(root: Path, budget_ignore: Sequence[str] = ()) -> list[int]:
    """Return the counted lines of each recent commit, newest first, merges aside."""
    # Counting lines in a partial clone would download the missing file contents.
    promisor = ["git", "config", "--get-regexp", r"^remote\..*\.promisor$"]
    if run_git(promisor, root).returncode == 0:
        return []
    log = run_git(
        [
            "git",
            "log",
            "--no-merges",
            f"--max-count={RECENT_COMMITS}",
            "--root",
            "--find-renames",
            "--numstat",
            "--no-ext-diff",
            "--no-textconv",
            "--no-relative",
            "--no-show-signature",
            "-z",
            "--format=%x01",
        ],
        root,
    )
    if log.returncode != 0:  # There are no commits yet.
        return []
    return [_size(commit, budget_ignore) for commit in log.stdout.split(b"\x01\0")[1:]]


def _size(numstat: bytes, budget_ignore: Sequence[str]) -> int:
    total = 0
    fields = iter(numstat.lstrip(b"\n").split(b"\0"))
    for field in fields:
        if not field:
            continue
        added, removed, name = field.split(b"\t", 2)
        old = None
        if not name:  # A rename is followed by the old and the new name.
            old, name = os.fsdecode(next(fields)), next(fields)
        file = FileDiff(os.fsdecode(name), old_path=old, is_binary=added == b"-")
        if not file.is_ignored and not outside_budget(file, budget_ignore):
            total += int(added) + int(removed)
    return total
