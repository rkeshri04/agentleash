from __future__ import annotations

import os
import subprocess

import pytest

from agentleash.diff_parser import (
    LOCKFILES,
    DiffLine,
    FileDiff,
    get_diff,
    parse_diff,
)
from agentleash.git import GitError

TEN_LINES = "".join(f"line {i}\n" for i in range(1, 11))


def only(files: list[FileDiff]) -> FileDiff:
    assert len(files) == 1, files
    return files[0]


def staged(repo) -> list[FileDiff]:
    return get_diff(cwd=repo.path)


# Normal diffs


def test_modified_file_reports_line_numbers_and_content(repo):
    repo.commit({"app.py": TEN_LINES})
    changed = TEN_LINES.replace("line 2\n", "two\n").replace("line 9\n", "")
    repo.stage("app.py", changed + "eleven\n")

    file = only(staged(repo))

    assert file.path == "app.py"
    assert file.old_path is None
    assert not (file.is_new or file.is_deleted or file.is_renamed or file.is_binary)
    assert file.removed == [DiffLine(2, "line 2"), DiffLine(9, "line 9")]
    assert file.added == [DiffLine(2, "two"), DiffLine(10, "eleven")]


def test_new_file(repo):
    repo.commit()
    repo.stage("pkg/new.py", "a\nb\n")

    file = only(staged(repo))

    assert file.path == "pkg/new.py"
    assert file.is_new
    assert file.added == [DiffLine(1, "a"), DiffLine(2, "b")]
    assert file.removed == []


def test_deleted_file(repo):
    repo.commit({"old.py": "a\nb\n"})
    repo.git("rm", "--quiet", "old.py")

    file = only(staged(repo))

    assert file.path == "old.py"
    assert file.is_deleted
    assert file.removed == [DiffLine(1, "a"), DiffLine(2, "b")]
    assert file.added == []


def test_multiple_files(repo):
    repo.commit({"a.py": "a\n", "b.py": "b\n"})
    repo.stage("a.py", "A\n")
    repo.stage("b.py", "B\n")

    assert [(f.path, f.added[0].content) for f in staged(repo)] == [
        ("a.py", "A"),
        ("b.py", "B"),
    ]


def test_staging_in_a_repo_without_commits(repo):
    repo.stage("first.py", "x\n")

    assert only(staged(repo)).is_new


def test_new_empty_file(repo):
    repo.commit()
    repo.stage("pkg/__init__.py", "")

    file = only(staged(repo))

    assert (file.path, file.is_new, file.added) == ("pkg/__init__.py", True, [])


def test_mode_only_change(repo):
    repo.commit({"run me.sh": "echo\n"})
    repo.git("update-index", "--chmod=+x", "run me.sh")

    file = only(staged(repo))

    assert (file.path, file.added, file.removed) == ("run me.sh", [], [])


# Renames


def test_pure_rename(repo):
    repo.commit({"old name.py": TEN_LINES})
    repo.git("mv", "old name.py", "new name.py")

    file = only(staged(repo))

    assert (file.old_path, file.path) == ("old name.py", "new name.py")
    assert file.is_renamed
    assert not file.is_new and not file.is_deleted
    assert file.added == [] and file.removed == []


def test_rename_with_edit(repo):
    repo.commit({"a.py": TEN_LINES})
    repo.git("mv", "a.py", "b.py")
    repo.stage("b.py", TEN_LINES.replace("line 5\n", "five\n"))

    file = only(staged(repo))

    assert (file.old_path, file.path, file.is_renamed) == ("a.py", "b.py", True)
    assert file.removed == [DiffLine(5, "line 5")]
    assert file.added == [DiffLine(5, "five")]


def test_rename_is_detected_even_if_disabled_in_config(repo):
    repo.git("config", "diff.renames", "false")
    repo.commit({"a.py": TEN_LINES})
    repo.git("mv", "a.py", "b.py")

    assert only(staged(repo)).is_renamed


# Binary files


def test_binary_files_are_excluded(repo):
    repo.commit({"logo.png": b"\x00\x01"})
    repo.stage("logo.png", b"\x00\x02")
    repo.stage("new.bin", b"\x00\x03")
    repo.stage("app.py", "x\n")

    assert only(staged(repo)).path == "app.py"


@pytest.mark.parametrize("name", ["logo.png", "my logo.png", 'my "logo".png'])
def test_parse_diff_flags_binary_files(repo, name):
    repo.commit()
    repo.stage(name, b"\x00\x01")

    file = only(parse_diff(repo.git("diff", "--cached")))

    assert (file.path, file.is_binary, file.is_new) == (name, True, True)
    assert file.is_ignored


# Lockfiles and minified bundles


@pytest.mark.parametrize(
    "name",
    [*sorted(LOCKFILES), "web/package-lock.json", "app.min.js", "css/site.min.css"],
)
def test_generated_files_are_excluded(repo, name):
    repo.commit()
    repo.stage(name, "generated\n")

    assert staged(repo) == []


@pytest.mark.parametrize(
    "name", ["package.json", "my-yarn.lock", "min.js", "app.min.js.map", "uv.lock.py"]
)
def test_similar_names_are_not_excluded(repo, name):
    repo.commit()
    repo.stage(name, "source\n")

    assert only(staged(repo)).path == name


@pytest.mark.parametrize(
    ("source", "target"), [("app.js", "app.min.js"), ("yarn.lock", "notes.txt")]
)
def test_rename_across_the_exclusion_boundary_is_kept(repo, source, target):
    repo.commit({source: TEN_LINES})
    repo.git("mv", source, target)

    assert only(staged(repo)).path == target


def test_rename_between_excluded_names_is_excluded(repo):
    repo.commit({"a.min.js": TEN_LINES})
    repo.git("mv", "a.min.js", "b.min.js")

    assert staged(repo) == []


# Empty diffs


@pytest.mark.parametrize("mode", ["staged", "unstaged"])
def test_empty_diff(repo, mode):
    repo.commit({"a.py": "a\n"})

    assert get_diff(mode, cwd=repo.path) == []


def test_parse_empty_text():
    assert parse_diff("") == []


# Diff modes


def test_staged_and_unstaged_are_separate(repo):
    repo.commit({"a.py": "a\n", "b.py": "b\n"})
    repo.stage("a.py", "staged\n")
    repo.write("b.py", "unstaged\n")

    assert only(get_diff("staged", cwd=repo.path)).path == "a.py"
    assert only(get_diff("unstaged", cwd=repo.path)).path == "b.py"


def test_worktree_mode_covers_staged_unstaged_and_untracked(repo):
    repo.commit({"a.py": "a\n", "b.py": "b\n"})
    repo.stage("a.py", "a2\n")
    repo.write("b.py", "b2\n")
    repo.write("new dir/c *.py", "c\n")
    repo.write("empty.py", "")
    repo.write("blob.bin", b"\x00\x01")
    repo.write("yarn.lock", "lock\n")

    (repo.path / "sub").mkdir()

    files = {f.path: f for f in get_diff("worktree", cwd=repo.path / "sub")}

    assert sorted(files) == ["a.py", "b.py", "empty.py", "new dir/c *.py"]
    assert files["new dir/c *.py"].is_new and files["empty.py"].is_new
    assert files["new dir/c *.py"].added == [DiffLine(1, "c")]
    assert not files["a.py"].is_new


def test_worktree_mode_honors_an_alternative_index(repo, monkeypatch, tmp_path):
    repo.commit({"a.py": "a\n"})
    index = tmp_path / "other-index"
    index.write_bytes((repo.path / ".git/index").read_bytes())
    before = index.read_bytes()
    monkeypatch.setenv("GIT_INDEX_FILE", str(index))
    repo.write("new.py", "n\n")

    assert only(get_diff("worktree", cwd=repo.path)).path == "new.py"
    assert index.read_bytes() == before


def test_base_mode_covers_only_commits_since_the_fork_point(repo):
    repo.commit({"a.py": "a\n"})
    repo.git("switch", "--quiet", "-c", "feature")
    repo.commit({"feature.py": "f\n"})
    repo.git("switch", "--quiet", "main")
    repo.commit({"main_only.py": "m\n"})
    repo.git("switch", "--quiet", "feature")
    repo.stage("uncommitted.py", "u\n")

    assert only(get_diff("base", base="main", cwd=repo.path)).path == "feature.py"


def test_paths_are_relative_to_the_repo_root(repo):
    repo.git("config", "diff.relative", "true")
    repo.commit()
    repo.stage("sub/a.py", "a\n")
    repo.stage("root.py", "r\n")

    files = get_diff(cwd=repo.path / "sub")

    assert [f.path for f in files] == ["root.py", "sub/a.py"]


@pytest.mark.parametrize(
    ("mode", "base"), [("bogus", None), ("base", None), ("staged", "main")]
)
def test_invalid_arguments(mode, base):
    with pytest.raises(ValueError):
        get_diff(mode, base=base)


# Robustness against user configuration


def test_user_git_config_does_not_change_the_result(repo, monkeypatch):
    repo.commit({"a.py": TEN_LINES})
    repo.stage("a.py", TEN_LINES.replace("line 3\n", "3\n").replace("line 6\n", "6\n"))
    expected = staged(repo)
    for key, value in {
        "diff.noprefix": "true",
        "diff.mnemonicprefix": "true",
        "diff.interHunkContext": "10",
        "diff.context": "5",
        "diff.external": "false",
        "color.ui": "always",
    }.items():
        repo.git("config", key, value)
    monkeypatch.setenv("GIT_DIFF_OPTS", "--unified=5")
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "false")

    assert staged(repo) == expected
    assert [line.number for line in only(expected).added] == [3, 6]


# Awkward content and paths


def test_content_that_looks_like_diff_syntax(repo):
    repo.commit({"a.txt": "-- old\n"})
    lines = ["++ new", "@@ -1 +1 @@", "diff --git a/x b/x", "\\ not a marker", ""]
    repo.stage("a.txt", "".join(f"{line}\n" for line in lines))

    file = only(staged(repo))

    assert file.path == "a.txt"
    assert [line.content for line in file.removed] == ["-- old"]
    assert [line.content for line in file.added] == lines


def test_missing_newline_at_end_of_file(repo):
    repo.commit({"a.py": "old"})
    repo.stage("a.py", "new")

    file = only(staged(repo))

    assert (file.removed, file.added) == ([DiffLine(1, "old")], [DiffLine(1, "new")])


def test_line_endings_and_control_characters(repo):
    repo.commit()
    repo.stage("a.py", "crlf\r\nform\x0cfeed\nseparator\n")

    contents = [line.content for line in only(staged(repo)).added]

    assert contents == ["crlf", "form\x0cfeed", "separator"]


def test_invalid_utf8_is_replaced(repo):
    repo.commit()
    repo.stage("latin1.py", b"caf\xe9\n")

    assert only(staged(repo)).added == [DiffLine(1, "caf�")]


@pytest.mark.parametrize(
    "name",
    [
        "with space.py",
        "ünïcode.py",
        "dir b/file.py",
        pytest.param(
            'quo"te\ttab\\slash.py',
            marks=pytest.mark.skipif(os.name == "nt", reason="invalid on Windows"),
        ),
    ],
)
def test_unusual_paths(repo, name):
    repo.commit()
    repo.stage(name, "x\n")

    assert only(staged(repo)).path == name


def test_octal_quoted_path():
    text = 'diff --git "a/\\303\\274.py" "b/\\303\\274.py"\nnew file mode 100644\n'

    assert only(parse_diff(text)).path == "ü.py"


def test_unmerged_files_are_skipped(repo):
    repo.commit({"a.py": "base\n", "b.py": "b\n"})
    repo.git("switch", "--quiet", "-c", "other")
    repo.commit({"a.py": "theirs\n"})
    repo.git("switch", "--quiet", "main")
    repo.commit({"a.py": "ours\n"})
    with pytest.raises(subprocess.CalledProcessError):
        repo.git("merge", "other")
    repo.write("b.py", "changed\n")

    file = only(get_diff("unstaged", cwd=repo.path))

    assert (file.path, file.added) == ("b.py", [DiffLine(1, "changed")])


# Errors


@pytest.mark.parametrize(
    "body",
    ["@@ -1,2 +0,0 @@\n-only one", "@@ -1 +1 @@\ngarbage\n"],
    ids=["truncated", "corrupt"],
)
def test_malformed_hunk_raises(body):
    with pytest.raises(GitError, match="diff hunk in a.py"):
        parse_diff(f"diff --git a/a.py b/a.py\n{body}")


@pytest.mark.parametrize("mode", ["staged", "unstaged"])
def test_outside_a_repository(tmp_path, mode):
    with pytest.raises(GitError, match="not inside a git working tree"):
        get_diff(mode, cwd=tmp_path)


def test_unknown_base(repo):
    repo.commit()

    with pytest.raises(GitError, match="git diff failed: fatal: bad revision"):
        get_diff("base", base="nope", cwd=repo.path)


def test_base_cannot_inject_options(repo):
    repo.commit()

    with pytest.raises(GitError):
        get_diff("base", base="--output=pwned", cwd=repo.path)

    assert not list(repo.path.glob("pwned*"))


def test_missing_directory(tmp_path):
    with pytest.raises(GitError, match="not a directory"):
        get_diff(cwd=tmp_path / "missing")


def test_git_not_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(GitError, match="could not run git"):
        get_diff(cwd=tmp_path)
