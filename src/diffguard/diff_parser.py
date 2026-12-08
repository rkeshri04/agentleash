"""Run ``git diff -U0`` and parse its output into :class:`FileDiff` objects."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field

LOCKFILES = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "uv.lock",
        "poetry.lock",
        "Cargo.lock",
    }
)
MINIFIED_SUFFIXES = (".min.js", ".min.css")

MODES = ("staged", "unstaged", "base", "worktree")

# Every flag after "diff" pins down output that user config could otherwise change.
_GIT_DIFF = (
    "git",
    "-c",
    "core.quotepath=false",
    "diff",
    "--unified=0",
    "--inter-hunk-context=0",
    "--find-renames",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-relative",
    "--submodule=short",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)

_HUNK_HEADER = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_QUOTED_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"')
_ESCAPE = re.compile(rb"\\([0-7]{3}|.)")
_ESCAPED_BYTES = {
    b"a": b"\a",
    b"b": b"\b",
    b"t": b"\t",
    b"n": b"\n",
    b"v": b"\v",
    b"f": b"\f",
    b"r": b"\r",
}


class GitError(Exception):
    """Git could not produce a usable diff. The CLI maps this to exit code 2."""


@dataclass(frozen=True, slots=True)
class DiffLine:
    """One added or removed line.

    ``number`` is 1-based, in the new file for added lines and in the old file
    for removed lines. ``content`` has no ``+``/``-`` marker or line ending.
    """

    number: int
    content: str


@dataclass(slots=True)
class FileDiff:
    """The changes to one file. Paths are relative to the repository root."""

    path: str
    old_path: str | None = None  # Set only for renames and copies.
    is_new: bool = False
    is_deleted: bool = False
    is_renamed: bool = False
    is_binary: bool = False
    added: list[DiffLine] = field(default_factory=list)
    removed: list[DiffLine] = field(default_factory=list)

    @property
    def is_ignored(self) -> bool:
        """Whether guardrail rules should skip this file.

        A rename or copy is skipped only if both ends are excluded, so that
        moving source code onto an excluded name stays visible.
        """
        if self.is_binary:
            return True
        paths = (self.path, self.old_path or self.path)
        return all(is_excluded_path(path) for path in paths)


def is_excluded_path(path: str) -> bool:
    """Whether ``path`` names a lockfile or a minified bundle."""
    name = path.rpartition("/")[2]
    return name in LOCKFILES or name.endswith(MINIFIED_SUFFIXES)


def get_diff(
    mode: str = "staged",
    *,
    base: str | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> list[FileDiff]:
    """Return the non-ignored file diffs for the repository containing ``cwd``.

    ``mode`` is ``"staged"`` (index against HEAD), ``"unstaged"`` (working tree
    against index), ``"base"`` (commits on HEAD since it forked from ``base``) or
    ``"worktree"`` (working tree, untracked files included, against HEAD).

    Raises :class:`GitError` if git is unavailable or the diff fails.
    """
    if mode not in MODES:
        raise ValueError(f"unknown diff mode: {mode!r}")
    if (mode == "base") != bool(base):
        raise ValueError("base is required for mode 'base' and invalid otherwise")

    if mode == "worktree":
        result = _diff_worktree(cwd)
    elif mode == "base":
        result = _diff([f"{base}...HEAD"], cwd)
    else:
        result = _diff([], cwd, options=["--cached"] if mode == "staged" else [])
    if result.returncode != 0:
        raise GitError(_describe_failure(result, cwd))
    output = result.stdout.decode("utf-8", errors="replace")
    return [file for file in parse_diff(output) if not file.is_ignored]


def _diff(
    revisions: list[str],
    cwd: str | os.PathLike[str] | None,
    *,
    options: list[str] = [],
    index: str | None = None,
) -> subprocess.CompletedProcess[bytes]:
    # --end-of-options keeps a base such as "--output=x" from being read as a flag.
    args = [*_GIT_DIFF, *options, "--end-of-options", *revisions, "--"]
    return run_git(args, cwd, index=index)


def _diff_worktree(
    cwd: str | os.PathLike[str] | None,
) -> subprocess.CompletedProcess[bytes]:
    # ":/" and --full-name cover the whole repository from any subdirectory.
    listing = ["git", "ls-files", "--others", "--exclude-standard", "--full-name"]
    listed = run_git([*listing, "-z", "--", ":/"], cwd)
    if listed.returncode != 0:
        raise GitError("not inside a git working tree")
    # A trailing slash marks a nested repository, whose files are not ours.
    untracked = [n for n in listed.stdout.split(b"\0") if n and not n.endswith(b"/")]
    if not untracked:
        return _diff_against_head(cwd)

    query = ["--show-toplevel", "--path-format=absolute", "--git-path", "index"]
    located = run_git(["git", "rev-parse", *query], cwd)
    if located.returncode != 0:
        raise GitError("cannot locate the git index")
    root, index = os.fsdecode(located.stdout).splitlines()

    import shutil
    import tempfile

    # git diff only sees files in the index. Marking them in a copy leaves the
    # user's own index alone, and lets git pair a moved file with its old path.
    with tempfile.TemporaryDirectory() as directory:
        scratch = os.path.join(directory, "index")
        if os.path.exists(index):
            # copy2 keeps the mtime git needs to notice just-modified files.
            shutil.copy2(index, scratch)
        add = ["git", "--literal-pathspecs", "add", "--intent-to-add"]
        add += ["--pathspec-from-file=-", "--pathspec-file-nul"]
        added = run_git(add, root, index=scratch, stdin=b"\0".join(untracked))
        if added.returncode != 0:
            detail = added.stderr.decode("utf-8", errors="replace").strip()
            raise GitError(f"cannot read untracked files: {detail}")
        return _diff_against_head(root, index=scratch)


def _diff_against_head(
    cwd: str | os.PathLike[str] | None, *, index: str | None = None
) -> subprocess.CompletedProcess[bytes]:
    result = _diff(["HEAD"], cwd, index=index)
    head = ["git", "rev-parse", "--verify", "--quiet", "HEAD"]
    if result.returncode == 0 or run_git(head, cwd).returncode == 0:
        return result
    # Before the first commit, everything is compared with the empty tree.
    empty = run_git(["git", "hash-object", "-t", "tree", "--stdin"], cwd, stdin=b"")
    return _diff([empty.stdout.decode().strip()], cwd, index=index)


def run_git(
    args: list[str],
    cwd: str | os.PathLike[str] | None,
    *,
    index: str | None = None,
    stdin: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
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


def _describe_failure(
    result: subprocess.CompletedProcess[bytes], cwd: str | os.PathLike[str] | None
) -> str:
    # Outside a repository, `git diff` complains about unknown options instead.
    probe = run_git(["git", "rev-parse", "--is-inside-work-tree"], cwd)
    if probe.stdout.strip() != b"true":
        return "not inside a git working tree"
    lines = result.stderr.decode("utf-8", errors="replace").strip().splitlines()
    detail = lines[0] if lines else f"exit status {result.returncode}"
    return f"git diff failed: {detail}"


def parse_diff(text: str) -> list[FileDiff]:
    """Parse unified diff text in git's format with ``a/`` and ``b/`` prefixes.

    Returns every file, including ignored ones. Combined diffs of unmerged
    files are skipped. Raises :class:`GitError` on a truncated or corrupt hunk.
    """
    files: list[FileDiff] = []
    current: FileDiff | None = None
    old_number = new_number = 0
    old_left = new_left = 0  # Lines still expected in the open hunk.

    # Not splitlines(): it also splits on form feeds and other characters that
    # are ordinary content to git.
    for line in text.split("\n"):
        # Inside a hunk the header counts decide what a line is, so content such
        # as "-- x" (shown as "--- x") is never mistaken for a file header.
        if old_left or new_left:
            marker, content = line[:1], line[1:].removesuffix("\r")
            if marker == "-" and old_left:
                current.removed.append(DiffLine(old_number, content))
                old_number += 1
                old_left -= 1
            elif marker == "+" and new_left:
                current.added.append(DiffLine(new_number, content))
                new_number += 1
                new_left -= 1
            elif marker == " " and old_left and new_left:
                old_number += 1
                new_number += 1
                old_left -= 1
                new_left -= 1
            elif marker != "\\":  # "\ No newline at end of file"
                raise GitError(f"malformed diff hunk in {current.path}")
        elif line.startswith("diff "):
            # "diff --cc" and "diff --combined" sections leave current unset.
            current = None
            if line.startswith("diff --git "):
                current = FileDiff(_header_path(line.removeprefix("diff --git ")))
                files.append(current)
        elif current is None:
            continue
        elif match := _HUNK_HEADER.match(line):
            old_start, old_count, new_start, new_count = match.groups(default="1")
            old_number, old_left = int(old_start), int(old_count)
            new_number, new_left = int(new_start), int(new_count)
        else:
            _apply_header(current, line)

    if old_left or new_left:
        raise GitError(f"truncated diff hunk in {current.path}")
    return files


def _apply_header(file: FileDiff, line: str) -> None:
    """Update ``file`` from one extended header line."""
    if line.startswith("new file mode "):
        file.is_new = True
    elif line.startswith("deleted file mode "):
        file.is_deleted = True
    elif line.startswith(("rename from ", "copy from ")):
        file.old_path = _unquote(line.split(" ", 2)[2])
    elif line.startswith("rename to "):
        file.path = _unquote(line.removeprefix("rename to "))
        file.is_renamed = True
    elif line.startswith("copy to "):
        file.path = _unquote(line.removeprefix("copy to "))
        file.is_new = True
    elif line.startswith("+++ ") and line != "+++ /dev/null":
        # Git appends a tab to names containing spaces.
        name = line.removeprefix("+++ ").removesuffix("\t")
        file.path = _unquote(name).removeprefix("b/")
    elif line.startswith("Binary files ") or line == "GIT binary patch":
        file.is_binary = True


def _header_path(names: str) -> str:
    """Extract the new path from the ``a/old b/new`` part of a diff header.

    This is the only source of the path for binary, empty and mode-only changes.
    Unquoted names may contain spaces, which makes the split ambiguous. When the
    two names are equal they split exactly in the middle; when they differ, the
    later "rename to"/"copy to" line supplies the path.
    """
    if names.endswith('"'):
        new = _QUOTED_TOKEN.findall(names)[-1]
        return _unquote(new).removeprefix("b/")
    middle = len(names) // 2
    old, new = names[:middle], names[middle + 1 :]
    if old[2:] == new[2:]:
        return new.removeprefix("b/")
    return names.rpartition(" b/")[2]


def _unquote(name: str) -> str:
    """Decode git's C-style quoting; return unquoted names unchanged."""
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name

    def decode(match: re.Match[bytes]) -> bytes:
        code = match[1]
        if len(code) == 3:
            return bytes([int(code, 8)])
        return _ESCAPED_BYTES.get(code, code)

    raw = _ESCAPE.sub(decode, name[1:-1].encode("utf-8"))
    return raw.decode("utf-8", errors="replace")
