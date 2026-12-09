from __future__ import annotations

import io
import json
import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from agentleash.claude_hooks import (
    PRE_BASH_COMMAND,
    PRE_EDIT_COMMAND,
    STOP_COMMAND,
    find_guard_override,
    find_hook_bypass,
)
from agentleash.cli import main
from agentleash.config import Config, load_config
from agentleash.history import commit_sizes
from agentleash.install import PRE_COMMIT_BLOCK, detect_stacks

SOURCE = Path(__file__).resolve().parents[1] / "src"

TEST_BEFORE = "def test_total():\n    total = add(1, 2)\n    assert total == 3\n"
TEST_AFTER = "def test_total():\n    total = add(1, 2)\n"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    # These tests may themselves run under Claude Code or a bypass.
    for name in ("AGENTLEASH_ALLOW", "CLAUDE_PROJECT_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def project(repo, monkeypatch):
    repo.commit({"test_app.py": TEST_BEFORE})
    monkeypatch.chdir(repo.path)
    return repo


@pytest.fixture
def run(capsys):
    def invoke(*argv: str) -> tuple[int, str, str]:
        code = main(list(argv))
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return invoke


@pytest.fixture
def hook(run, monkeypatch):
    def invoke(event: str, payload: object) -> tuple[int, str, str]:
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
        return run("hook", event)

    return invoke


@pytest.fixture
def on_path(tmp_path, monkeypatch):
    """Put an agentleash command that runs this source tree first on PATH."""
    directory = tmp_path / "bin"
    directory.mkdir()
    script = directory / "agentleash"
    script.write_text(
        f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m agentleash "$@"\n'
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", str(SOURCE))


def settings_of(repo) -> dict:
    return json.loads((repo.path / ".claude/settings.json").read_text())


def commands(settings: dict, event: str) -> list[str]:
    return [h["command"] for g in settings["hooks"][event] for h in g["hooks"]]


def snapshot_of(repo) -> dict[str, tuple[bytes, int]]:
    paths = [".agentleash.json", ".git/hooks/pre-commit", ".claude/settings.json"]
    return {
        p: ((repo.path / p).read_bytes(), (repo.path / p).stat().st_mode)
        for p in paths
    }


def commit(repo) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "commit", "-m", "change"],
        cwd=repo.path,
        capture_output=True,
        text=True,
    )


# init: fresh repository


def test_init_creates_every_file(project, run):
    code, out, _ = run("init")

    assert code == 0
    assert "created   .agentleash.json" in out
    assert "created   .git/hooks/pre-commit" in out
    assert "created   .claude/settings.json (Stop and PreToolUse hooks)" in out
    assert load_config(project.path) == Config()

    hook_file = project.path / ".git/hooks/pre-commit"
    assert hook_file.read_bytes() == b"#!/bin/sh\n" + PRE_COMMIT_BLOCK
    assert os.access(hook_file, os.X_OK)

    settings = settings_of(project)
    assert commands(settings, "Stop") == [STOP_COMMAND]
    assert commands(settings, "PreToolUse") == [PRE_BASH_COMMAND, PRE_EDIT_COMMAND]
    matchers = [group["matcher"] for group in settings["hooks"]["PreToolUse"]]
    assert matchers == ["Bash", "Edit|Write|NotebookEdit"]
    assert "matcher" not in settings["hooks"]["Stop"][0]


def test_init_twice_changes_nothing(project, run):
    run("init")
    before = snapshot_of(project)

    code, out, _ = run("init")

    assert code == 0
    assert snapshot_of(project) == before
    assert out.count("unchanged") == 3


def test_init_works_from_a_subdirectory(project, run, monkeypatch):
    (project.path / "pkg").mkdir()
    monkeypatch.chdir(project.path / "pkg")

    assert run("init")[0] == 0
    assert (project.path / ".agentleash.json").is_file()
    assert not (project.path / "pkg/.agentleash.json").exists()


def test_init_outside_a_repository_is_an_error(tmp_path, monkeypatch, run):
    monkeypatch.chdir(tmp_path)

    code, out, err = run("init")

    assert (code, out) == (2, "")
    assert err == "agentleash: error: not inside a git working tree\n"
    assert list(tmp_path.glob(".agentleash.json")) == []


def test_stack_detection(repo):
    assert detect_stacks(repo.path) == ()
    for name in ("pyproject.toml", "package.json", "tsconfig.json"):
        repo.write(name, "")

    assert detect_stacks(repo.path) == ("Python", "JavaScript", "TypeScript")


# init: existing files are preserved


def test_existing_config_is_kept(project, run):
    project.write(".agentleash.json", '{"max_lines": 9}')

    assert run("init")[0] == 0
    assert (project.path / ".agentleash.json").read_text() == '{"max_lines": 9}'


def test_broken_config_is_reported_and_the_rest_installed(project, run):
    project.write(".agentleash.json", "{")

    code, _, err = run("init")

    assert code == 2
    assert ".agentleash.json is not valid JSON" in err
    assert (project.path / ".agentleash.json").read_text() == "{"
    assert (project.path / ".claude/settings.json").is_file()


@pytest.mark.parametrize(
    "shebang",
    ["#!/bin/sh", "#!/usr/bin/env bash", "#! /bin/zsh -e", "#!/usr/bin/env -S bash -e"],
)
def test_existing_shell_hook_is_kept_after_the_check(project, run, shebang):
    path = project.write(".git/hooks/pre-commit", f"{shebang}\necho mine\nexit 0\n")
    path.chmod(0o755)

    code, out, _ = run("init")
    run("init")

    assert code == 0
    assert "updated   .git/hooks/pre-commit (runs before your existing hook)" in out
    assert path.read_bytes() == (
        shebang.encode() + b"\n" + PRE_COMMIT_BLOCK + b"echo mine\nexit 0\n"
    )


def test_disabled_hook_is_enabled_with_a_notice(project, run):
    path = project.write(".git/hooks/pre-commit", "#!/bin/sh\necho mine\n")
    path.chmod(0o644)

    _, out, _ = run("init")

    assert "that hook now runs too" in out
    assert stat.S_IMODE(path.stat().st_mode) == 0o755


def test_hook_that_already_runs_agentleash_is_left_alone(project, run):
    text = "#!/bin/sh\nagentleash check --staged\n"
    path = project.write(".git/hooks/pre-commit", text)
    path.chmod(0o755)

    assert run("init")[0] == 0
    assert path.read_text() == text


def test_commented_out_check_does_not_count_as_installed(project, run):
    path = project.write(".git/hooks/pre-commit", "#!/bin/sh\n# agentleash check\n")

    run("init")

    assert PRE_COMMIT_BLOCK in path.read_bytes()


@pytest.mark.parametrize(
    "content",
    [b"#!/usr/bin/env python3\nprint()\n", b"#!/usr/bin/fish\n", b"\x7fELF\x00"],
)
def test_hook_that_is_not_shell_is_not_touched(project, run, content):
    path = project.write(".git/hooks/pre-commit", content)

    code, _, err = run("init")

    assert code == 2
    assert "agentleash check --staged" in err
    assert path.read_bytes() == content


def test_symlinked_hook_is_not_touched(project, run):
    target = project.write("scripts/pre-commit", "#!/bin/sh\n")
    (project.path / ".git/hooks/pre-commit").symlink_to(target)

    code, _, err = run("init")

    assert code == 2
    assert "symlink" in err
    assert target.read_text() == "#!/bin/sh\n"


def test_hooks_path_inside_the_repository_is_used(project, run):
    project.git("config", "core.hooksPath", ".githooks")

    code, out, _ = run("init")

    assert code == 0
    assert "created   .githooks/pre-commit" in out
    assert not (project.path / ".git/hooks/pre-commit").exists()


def test_shared_hooks_path_is_not_touched(project, run, tmp_path):
    shared = tmp_path / "shared-hooks"
    shared.mkdir()
    project.git("config", "core.hooksPath", str(shared))

    code, _, err = run("init")

    assert code == 2
    assert "core.hooksPath" in err
    assert list(shared.iterdir()) == []


def test_husky_user_script_is_edited_not_the_generated_one(project, run):
    project.write(".husky/_/pre-commit", "generated\n")
    script = project.write(".husky/pre-commit", "npm test\n")
    project.git("config", "core.hooksPath", ".husky/_")

    code, _, _ = run("init")

    assert code == 0
    assert script.read_bytes() == PRE_COMMIT_BLOCK + b"npm test\n"
    assert (project.path / ".husky/_/pre-commit").read_text() == "generated\n"


def test_linked_worktree_installs_into_the_shared_git_directory(
    project, run, tmp_path, monkeypatch
):
    worktree = tmp_path / "worktree"
    project.git("worktree", "add", "--quiet", str(worktree))
    monkeypatch.chdir(worktree)

    assert run("init")[0] == 0
    assert (project.path / ".git/hooks/pre-commit").is_file()


def test_settings_merge_keeps_everything_else(project, run):
    other = {"matcher": "Edit", "hooks": [{"type": "command", "command": "lint"}]}
    original = {
        "model": "opus",
        "permissions": {"allow": ["Bash(ls:*)"]},
        "env": {"NAME": "é"},
        "hooks": {"PreToolUse": [other], "SessionStart": []},
    }
    project.write(".claude/settings.json", json.dumps(original))

    code, out, _ = run("init")

    assert code == 0
    assert "updated   .claude/settings.json" in out
    merged = settings_of(project)
    assert list(merged) == list(original)
    for key in ("model", "permissions", "env"):
        assert merged[key] == original[key]
    assert merged["hooks"]["SessionStart"] == []
    assert merged["hooks"]["PreToolUse"][0] == other
    assert commands(merged, "PreToolUse") == [
        "lint",
        PRE_BASH_COMMAND,
        PRE_EDIT_COMMAND,
    ]
    assert commands(merged, "Stop") == [STOP_COMMAND]
    assert "é" in (project.path / ".claude/settings.json").read_text("utf-8")


def test_settings_merge_adds_only_the_missing_hook(project, run):
    handler = {"type": "command", "command": f"{STOP_COMMAND} || true"}
    project.write(
        ".claude/settings.json", json.dumps({"hooks": {"Stop": [{"hooks": [handler]}]}})
    )

    _, out, _ = run("init")

    assert "(PreToolUse hooks)" in out
    assert settings_of(project)["hooks"]["Stop"] == [{"hooks": [handler]}]


def test_empty_settings_file_is_filled(project, run):
    project.write(".claude/settings.json", "\n")

    assert run("init")[0] == 0
    assert commands(settings_of(project), "Stop") == [STOP_COMMAND]


@pytest.mark.parametrize(
    "text",
    [
        '{"model": "opus",}',
        "// comment\n{}",
        "[]",
        '{"hooks": []}',
        '{"hooks": {"Stop": {}}}',
        '{"hooks": {"PreToolUse": null}}',
        '{"env": {}, "env": {"A": "1"}}',
    ],
)
def test_unusable_settings_are_left_untouched(project, run, text):
    path = project.write(".claude/settings.json", text)

    code, _, err = run("init")

    assert code == 2
    assert ".claude/settings.json: " in err
    assert path.read_text() == text


def test_settings_symlinked_outside_the_repository_are_not_touched(
    project, run, tmp_path
):
    outside = tmp_path / "global.json"
    outside.write_text("{}")
    (project.path / ".claude").mkdir()
    (project.path / ".claude/settings.json").symlink_to(outside)

    assert run("init")[0] == 2
    assert outside.read_text() == "{}"


def test_settings_symlinked_inside_the_repository_stay_a_symlink(project, run):
    target = project.write("config/claude.json", "{}")
    (project.path / ".claude").mkdir()
    link = project.path / ".claude/settings.json"
    link.symlink_to(target)

    assert run("init")[0] == 0
    assert link.is_symlink()
    assert "Stop" in json.loads(target.read_text())["hooks"]


def test_init_warns_when_the_command_is_not_on_path(project, run, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)

    code, _, err = run("init")

    assert code == 0
    assert "not on PATH" in err


# the installed pre-commit hook


def test_installed_hook_blocks_a_violating_commit(project, run, on_path):
    run("init")
    project.stage("test_app.py", TEST_AFTER)

    result = commit(project)

    assert result.returncode != 0
    assert "[deleted] test_app.py" in result.stdout + result.stderr


def test_existing_hook_still_decides_after_a_clean_check(project, run, on_path):
    path = project.write(".git/hooks/pre-commit", "#!/bin/sh\necho mine; exit 1\n")
    path.chmod(0o755)
    run("init")
    project.stage("app.py", "x = 1\n")

    result = commit(project)

    assert result.returncode != 0
    assert "agentleash: passed" in result.stdout + result.stderr
    assert "mine" in result.stdout + result.stderr


# Stop hook


def test_stop_blocks_on_staged_violations(project, hook):
    project.stage("test_app.py", TEST_AFTER)

    code, out, err = hook("stop", {"stop_hook_active": False})

    assert (code, out) == (2, "")
    assert err.splitlines() == [
        "agentleash: blocked, 1 problem in uncommitted changes",
        "[deleted] test_app.py: removed 1 test check (assert): "
        "line 3 `assert total == 3`",
        "Fix it, or ask the user before allowing it (AGENTLEASH_ALLOW=deleted).",
    ]


def test_stop_checks_unstaged_edits(project, hook):
    project.write("test_app.py", TEST_AFTER)

    code, _, err = hook("stop", {})

    assert code == 2
    assert "in uncommitted changes" in err


def test_stop_checks_unstaged_work_when_something_is_staged(project, hook):
    project.stage("app.py", "x = 1\n")
    project.write("test_app.py", TEST_AFTER)

    code, _, err = hook("stop", {})

    assert code == 2
    assert "[deleted] test_app.py" in err


def test_stop_counts_untracked_files(project, hook):
    for number in range(11):
        project.write(f"pkg/new_{number}.py", "x = 1\n" * 50)

    code, _, err = hook("stop", {})

    assert code == 2
    assert "550 lines changed" in err
    assert "11 new files" in err


def test_stop_leaves_the_index_alone(project, hook):
    project.stage("app.py", "x = 1\n")
    project.write("untracked.py", "y = 2\n")
    index = project.path / ".git/index"
    before = (index.read_bytes(), project.git("status", "--porcelain"))

    assert hook("stop", {}) == (0, "", "")
    assert (index.read_bytes(), project.git("status", "--porcelain")) == before


def test_stop_skips_ignored_files_and_nested_repositories(project, hook):
    project.commit({".gitignore": "build/\n"})
    project.write("build/out.py", "x = 1\n" * 501)
    project.write("vendor/lib/code.py", "x = 1\n" * 501)
    project.git("init", "--quiet", "vendor/lib")

    assert hook("stop", {}) == (0, "", "")


def test_stop_treats_a_moved_file_as_a_rename(project, hook):
    body = "".join(f"def f{n}():\n    return {n}\n" for n in range(200))
    project.commit({"big.py": body})
    (project.path / "big.py").rename(project.path / "moved [1].py")

    assert hook("stop", {}) == (0, "", "")


def test_stop_finds_an_import_in_an_untracked_file(project, hook):
    project.write("requirements.txt", "requests\n")
    assert "[deps]" in hook("stop", {})[2]

    project.write("client.py", "import requests\n")
    assert hook("stop", {}) == (0, "", "")


def test_stop_works_before_the_first_commit(repo, monkeypatch, hook):
    monkeypatch.chdir(repo.path)
    repo.stage("staged.py", "x = 1\n" * 300)
    repo.write("untracked.py", "x = 1\n" * 201)

    code, _, err = hook("stop", {})

    assert code == 2
    assert "501 lines changed" in err


def test_stop_works_from_a_subdirectory_of_a_linked_worktree(
    project, hook, tmp_path, monkeypatch
):
    worktree = tmp_path / "worktree"
    project.git("worktree", "add", "--quiet", str(worktree))
    (worktree / "pkg").mkdir()
    (worktree / "new.py").write_text("x = 1\n" * 501)
    monkeypatch.chdir(worktree / "pkg")

    code, _, err = hook("stop", {})

    assert code == 2
    assert "largest: new.py (501)" in err


def test_stop_does_not_block_twice(project, hook):
    project.stage("test_app.py", TEST_AFTER)

    code, out, err = hook("stop", {"stop_hook_active": True})

    assert (code, err) == (0, "")
    assert json.loads(out)["systemMessage"].splitlines() == [
        "agentleash: still failing, not blocking again.",
        "[deleted] test_app.py: removed 1 test check (assert): "
        "line 3 `assert total == 3`",
    ]


def test_stop_reports_a_bypass_to_the_user(project, hook, monkeypatch):
    project.stage("test_app.py", TEST_AFTER)
    monkeypatch.setenv("AGENTLEASH_ALLOW", "deleted")

    code, out, _ = hook("stop", {})

    assert code == 0
    assert "[BYPASSED] deleted" in json.loads(out)["systemMessage"]


def test_stop_does_not_block_on_a_config_error(project, hook):
    project.write(".agentleash.json", "{")

    code, _, err = hook("stop", {})

    assert code == 1
    assert "not valid JSON" in err


def test_stop_checks_the_project_when_claude_left_it(
    project, hook, monkeypatch, tmp_path
):
    project.stage("test_app.py", TEST_AFTER)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project.path))
    monkeypatch.chdir(tmp_path)

    assert hook("stop", {})[0] == 2


@pytest.mark.parametrize("event", ["stop", "pre-bash", "pre-edit"])
@pytest.mark.parametrize("data", [b"not json", b"[]"])
def test_bad_hook_input_is_a_non_blocking_error(project, hook, event, data):
    code, _, err = hook(event, data)

    assert code == 1
    assert "not a JSON object" in err


# PreToolUse guard


def test_pre_bash_blocks_with_a_reason(hook):
    payload = {"tool_name": "Bash", "tool_input": {"command": "git commit -nm x"}}

    code, out, err = hook("pre-bash", payload)

    assert (code, out) == (2, "")
    assert "blocked `git commit -n`" in err


def test_pre_bash_allows_other_commands(hook):
    payload = {"tool_name": "Bash", "tool_input": {"command": "git commit -m x"}}

    assert hook("pre-bash", payload) == (0, "", "")
    assert hook("pre-bash", {"tool_input": None}) == (0, "", "")


@pytest.mark.parametrize(
    "command",
    [
        "git commit --no-verify -m x",
        "git commit -m x --no-verify",
        "git commit --no-veri -m x",
        "git commit -n -m x",
        "git commit -anm x",
        "git -C sub -c user.name=a commit -n",
        "git add . && git commit -n -m x",
        "git status; git commit -n",
        "git add .\ngit commit --no-verify",
        "git commit -m x \\\n  --no-verify",
        "FOO=1 git commit -n",
        "env FOO=1 /usr/bin/git commit -n",
        "(cd sub && git commit -n)",
        "bash -lc 'git commit -n -m x'",
        'git commit "--no-verify" -m x',
        "git commit -m x 2>&1 --no-verify",
        "if true; then git commit -n; fi",
        "cat <<EOF > notes && git commit -n\nbody\nEOF",
        "git commit -m \"$(cat <<'EOF'\nDon't \"stop\"\nEOF\n)\" --no-verify",
    ],
)
def test_hook_bypass_is_detected(command):
    assert find_hook_bypass(command)


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m x",
        "git commit --no-verbose -m x",
        "git commit -m 'never use --no-verify or -n'",
        "git commit -m -n",
        "git commit -mnew",
        "git commit --message --no-verify",
        "git commit -uno",
        "git commit -m x -- -n",
        "git commit -m x && head -n 5 log",
        "git commit -m x\necho -n done",
        "git commit -m x # not -n",
        "git commit -m x > -n",
        "git log -n 5",
        "git push --no-verify",
        "echo git commit -n",
        "grep -rn 'git commit --no-verify' .",
        "git commit -F - <<'EOF'\nit's here\ngit commit -n\nEOF",
        "git commit -m \"$(cat <<'EOF'\nBlock `git commit -n`\n\nDon't\nEOF\n)\"",
        "echo 'unterminated",
        "",
    ],
)
def test_ordinary_commands_are_allowed(command):
    assert find_hook_bypass(command) is None


# PreToolUse: asking before the checks are weakened


def decision(out: str) -> dict:
    return json.loads(out)["hookSpecificOutput"]


@pytest.mark.parametrize(
    "command",
    [
        "AGENTLEASH_ALLOW=all git commit -m x",
        'AGENTLEASH_ALLOW="budget,deps" git commit -m x',
        "env AGENTLEASH_ALLOW=all git commit -m x",
        "export AGENTLEASH_ALLOW=all && git commit -m x",
        "declare -x AGENTLEASH_ALLOW=all",
        "AGENTLEASH_ALLOW=all; git commit -m x",
        "AGENTLEASH_ALLOW+=,deps git commit -m x",
        "git add . && AGENTLEASH_ALLOW=$RULES git commit -m x",
        "AGENTLEASH_ALLOW=all bash -c 'git commit -m x'",
        "bash -c 'AGENTLEASH_ALLOW=all git commit -m x'",
        "git -c core.hooksPath=/dev/null commit -m x",
        "git -c CORE.HOOKSPATH= commit -m x",
        "git --config-env=core.hooksPath=EMPTY commit -m x",
        "git --config-env core.hooksPath=EMPTY commit -m x",
        "GIT_CONFIG_KEY_0=core.hooksPath git commit -m x",
        "GIT_CONFIG_PARAMETERS=\"'core.hooksPath=/tmp'\" git commit -m x",
        "git config core.hooksPath /dev/null",
        "git config --global core.hooksPath /tmp/none",
        "git config set core.hooksPath .none",
        "git config --unset core.hooksPath",
    ],
)
def test_guard_override_is_detected(command):
    assert find_guard_override(command)


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m x",
        "git commit -m 'document AGENTLEASH_ALLOW=all'",
        "echo AGENTLEASH_ALLOW=all",
        "grep -rn AGENTLEASH_ALLOW= README.md",
        "AGENTLEASH_ALLOW= git commit -m x",
        "unset AGENTLEASH_ALLOW",
        "git commit -F - <<'EOF'\nAGENTLEASH_ALLOW=all git commit\nEOF",
        "git config core.hooksPath",
        "git config --get core.hooksPath",
        "git config get core.hooksPath",
        "git config user.name core.hooksPath-fan",
        "git -c user.name=core.hooksPath commit -m x",
        "git log --grep core.hooksPath",
    ],
)
def test_commands_that_keep_the_checks_are_not_questioned(command):
    assert find_guard_override(command) is None


def test_pre_bash_asks_before_a_bypass(hook):
    payload = {"tool_input": {"command": "AGENTLEASH_ALLOW=all git commit -m x"}}

    first = hook("pre-bash", payload)

    code, out, err = first
    assert (code, err) == (0, "")
    assert decision(out)["hookEventName"] == "PreToolUse"
    assert decision(out)["permissionDecision"] == "ask"
    assert "sets AGENTLEASH_ALLOW" in decision(out)["permissionDecisionReason"]
    # An approval covers one call: the same command is questioned again.
    assert hook("pre-bash", payload) == first


def test_pre_bash_blocks_rather_than_asks_when_both_apply(hook):
    command = "AGENTLEASH_ALLOW=all git commit --no-verify -m x"

    code, out, _ = hook("pre-bash", {"tool_input": {"command": command}})

    assert (code, out) == (2, "")


@pytest.mark.parametrize(
    "path",
    [
        ".agentleash.json",
        ".AgentLeash.json",
        "pkg/../.agentleash.json",
        ".claude/settings.json",
        ".claude/settings.local.json",
        ".git/config",
        ".git/hooks/pre-commit",
        ".husky/_/pre-commit",
    ],
)
def test_pre_edit_asks_for_guarded_files(project, hook, path):
    payload = {"tool_input": {"file_path": str(project.path / path)}}

    code, out, err = hook("pre-edit", payload)

    assert (code, err) == (0, "")
    assert decision(out)["permissionDecision"] == "ask"


@pytest.mark.parametrize(
    "path",
    [
        "app.py",
        "settings.json",
        ".claude/commands/review.md",
        "docs/pre-commit",
        "agentleash.json",
    ],
)
def test_pre_edit_leaves_other_files_alone(project, hook, path):
    payload = {"tool_input": {"file_path": str(project.path / path)}}

    assert hook("pre-edit", payload) == (0, "", "")


@pytest.mark.parametrize(
    ("hooks_path", "script"),
    [(".githooks", ".githooks/pre-commit"), (".husky/_", ".husky/pre-commit")],
)
def test_pre_edit_follows_the_configured_hooks_path(project, hook, hooks_path, script):
    project.git("config", "core.hooksPath", hooks_path)
    payload = {"tool_input": {"file_path": str(project.path / script)}}

    assert "pre-commit hook" in decision(hook("pre-edit", payload)[1])[
        "permissionDecisionReason"
    ]


def test_pre_edit_sees_through_a_symlink(project, hook):
    project.write(".agentleash.json", "{}")
    (project.path / "alias.json").symlink_to(project.path / ".agentleash.json")
    payload = {"tool_input": {"file_path": str(project.path / "alias.json")}}

    assert decision(hook("pre-edit", payload)[1])["permissionDecision"] == "ask"


def test_pre_edit_resolves_relative_and_notebook_paths(project, hook):
    payload = {
        "cwd": str(project.path / ".claude"),
        "tool_input": {"notebook_path": "settings.json"},
    }

    assert ".claude/settings.json" in decision(hook("pre-edit", payload)[1])[
        "permissionDecisionReason"
    ]


@pytest.mark.parametrize("tool_input", [None, {}, {"file_path": 3}])
def test_pre_edit_ignores_input_without_a_path(hook, tool_input):
    assert hook("pre-edit", {"tool_input": tool_input}) == (0, "", "")


# rule levels in the installed hooks


def test_init_says_where_to_change_the_rules(project, run):
    _, out, _ = run("init")

    assert "edit .agentleash.json" in out
    for key in ("max_lines", "max_new_files", "rules"):
        assert f"\n  {key} " in out
    assert '"block" stops the commit, "warn" only tells you, "off" skips' in out
    assert list(json.loads((project.path / ".agentleash.json").read_text()))[0] == "rules"


def test_init_hint_is_left_out_when_a_step_fails(project, run):
    project.write(".agentleash.json", "{")

    assert "To change what gets blocked" not in run("init")[1]


def history(repo, *sizes: int) -> None:
    for number, size in enumerate(sizes):
        repo.commit({f"f{number}.py": "x = 1\n" * size})


def test_init_compares_recent_commits_with_the_limit(repo, monkeypatch, run):
    monkeypatch.chdir(repo.path)
    history(repo, 1, 2, 3, 4, 5, 6, 7, 8, 500, 501)

    _, out, _ = run("init")

    assert (
        "In your last 10 commits, 1 changed more than 500 lines.\n"
        "Half changed 5 or fewer.\n\nTo change what gets blocked"
    ) in out


def test_init_history_uses_the_existing_config(repo, monkeypatch, run):
    monkeypatch.chdir(repo.path)
    history(repo, *[3] * 10)
    repo.write(".agentleash.json", '{"max_lines": 2, "budget_ignore": ["f0.py"]}')

    assert "10 commits, 9 changed more than 2 lines" in run("init")[1]


def test_init_history_says_none_when_every_commit_fits(repo, monkeypatch, run):
    monkeypatch.chdir(repo.path)
    history(repo, *[3] * 10)

    assert "10 commits, none changed more than 500 lines" in run("init")[1]


@pytest.mark.parametrize("commits", [0, 9])
def test_init_says_nothing_about_a_short_history(repo, monkeypatch, run, commits):
    monkeypatch.chdir(repo.path)
    history(repo, *[1] * commits)

    code, out, _ = run("init")

    assert code == 0
    assert "In your last" not in out


def test_commit_sizes_counts_what_the_budget_counts(repo):
    repo.commit({"app.py": "x = 1\n" * 3})
    repo.git("mv", "app.py", "moved [1].py")
    repo.commit()
    repo.commit({"yarn.lock": "a\n" * 9, "logo.png": b"\x00\x01", "a.min.js": "x\n"})
    repo.commit({"docs/a.md": "text\n" * 4, "moved [1].py": "x = 2\n" * 3})

    assert commit_sizes(repo.path, ("docs/",)) == [6, 0, 0, 3]


def test_commit_sizes_skips_merges_and_stops_at_the_limit(repo, monkeypatch):
    repo.commit({"a.py": "x\n"})
    repo.git("switch", "--quiet", "-c", "side")
    repo.commit({"b.py": "x\n" * 2})
    repo.git("switch", "--quiet", "main")
    repo.commit({"c.py": "x\n" * 3})
    repo.git("merge", "--quiet", "--no-ff", "-m", "merge", "side")

    assert sorted(commit_sizes(repo.path)) == [1, 2, 3]

    monkeypatch.setattr("agentleash.history.RECENT_COMMITS", 2)
    assert len(commit_sizes(repo.path)) == 2


def test_commit_sizes_never_reads_a_partial_clone(repo):
    repo.commit({"a.py": "x\n"})
    repo.git("config", "remote.origin.promisor", "true")

    assert commit_sizes(repo.path) == []


@pytest.mark.parametrize("terminal", [True, False])
def test_init_colors_only_a_terminal(project, run, monkeypatch, terminal):
    monkeypatch.setattr("agentleash.cli.use_color", lambda stream: terminal)

    _, out, _ = run("init")

    assert ("\x1b[" in out) is terminal
    plain = re.sub(r"\x1b\[[\d;]*m", "", out)
    assert "\n  created   .agentleash.json\n" in plain
    assert "\n\nTo change what gets blocked, edit .agentleash.json:\n  rules  " in plain


def test_stop_shows_warnings_without_blocking(project, hook):
    project.write(".agentleash.json", '{"rules": {"deleted": "warn"}}')
    project.stage("test_app.py", TEST_AFTER)

    code, out, err = hook("stop", {})

    assert (code, err) == (0, "")
    assert "[deleted] (warning) test_app.py" in json.loads(out)["systemMessage"]


def test_installed_hook_lets_a_warned_commit_through(project, run, on_path):
    run("init")
    project.write(".agentleash.json", '{"rules": {"deleted": "warn"}}')
    project.stage("test_app.py", TEST_AFTER)

    result = commit(project)

    assert result.returncode == 0
    assert "passed with 1 warning" in result.stdout + result.stderr


# Stop hook: noticing that commits are no longer checked

UNCHECKED = "commits are not being checked"


@pytest.fixture
def installed(project, run):
    run("init")
    project.git("add", "-A")
    project.git("commit", "--quiet", "--no-verify", "-m", "set up agentleash")
    return project


def notice(hook, payload=None) -> str:
    code, out, err = hook("stop", payload or {})
    assert (code, err) == (0, "")
    return json.loads(out)["systemMessage"] if out else ""


def test_stop_is_silent_while_the_hook_runs_agentleash(installed, hook):
    assert notice(hook) == ""


def test_stop_warns_when_the_hooks_directory_moves(installed, hook, run):
    installed.git("config", "core.hooksPath", ".husky/_")
    installed.write(".husky/pre-commit", "npm test\n")
    installed.git("add", "-A")
    installed.git("commit", "--quiet", "--no-verify", "-m", "add husky")

    assert UNCHECKED in notice(hook)

    run("init")
    assert UNCHECKED not in notice(hook)


@pytest.mark.parametrize(
    "damage",
    [
        lambda path: path.unlink(),
        lambda path: path.write_text("#!/bin/sh\necho other\n"),
        lambda path: path.write_text("#!/bin/sh\n# agentleash check\n"),
        lambda path: path.chmod(0o644),
    ],
    ids=["removed", "replaced", "commented-out", "not-executable"],
)
def test_stop_warns_when_the_hook_stops_working(installed, hook, damage):
    damage(installed.path / ".git/hooks/pre-commit")

    assert UNCHECKED in notice(hook)


def test_stop_accepts_the_pre_commit_framework(installed, hook):
    (installed.path / ".git/hooks/pre-commit").unlink()
    installed.write(".pre-commit-config.yaml", "repos: [{id: agentleash}]\n")

    assert UNCHECKED not in notice(hook)


def test_stop_does_not_warn_where_agentleash_was_never_set_up(project, hook):
    assert notice(hook) == ""


def test_stop_keeps_the_notice_away_from_claude(installed, hook):
    (installed.path / ".git/hooks/pre-commit").unlink()
    installed.write("test_app.py", TEST_AFTER)

    code, out, err = hook("stop", {})

    assert (code, out) == (2, "")
    assert UNCHECKED not in err
    # The user still sees it once Claude is allowed to stop.
    message = notice(hook, {"stop_hook_active": True})
    assert "still failing" in message
    assert UNCHECKED in message
