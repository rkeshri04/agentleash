from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from diffguard import __version__
from diffguard.cli import main
from diffguard.config import RULES
from diffguard.demo import demo_report
from diffguard.formatter import format_report, use_color
from diffguard.rules import Report, Violation

SOURCE = Path(__file__).resolve().parents[1] / "src"

TEST_BEFORE = "def test_total():\n    total = add(1, 2)\n    assert total == 3\n"
TEST_AFTER = "def test_total():\n    total = add(1, 2)\n"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    # The developer's own settings must not change what these tests see.
    for name in ("DIFFGUARD_ALLOW", "NO_COLOR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def project(repo, monkeypatch):
    repo.commit({"test_app.py": TEST_BEFORE})
    monkeypatch.chdir(repo.path)
    return repo


@pytest.fixture
def run(capsys):
    def invoke(*argv: str) -> tuple[int, str, str]:
        try:
            code = main(list(argv))
        except SystemExit as error:
            code = error.code
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return invoke


# check: results


def test_clean_staged_change_passes(project, run):
    project.stage("app.py", "x = 1\ny = 2\n")

    code, out, err = run("check")

    assert (code, err) == (0, "")
    assert out == "diffguard: passed, 1 file (+2 -0) in staged changes\n"


def test_empty_diff_passes(project, run):
    code, out, _ = run("check")

    assert (code, out) == (0, "diffguard: passed, no staged changes\n")


def test_violation_report(project, run):
    project.stage("test_app.py", TEST_AFTER)

    code, out, err = run("check")

    assert (code, err) == (1, "")
    assert out.splitlines() == [
        "diffguard: 1 violation in staged changes",
        "[deleted] test_app.py: 1 test assertion deleted: "
        "line 3 `assert total == 3`",
        "Fix the violations above. If a change is intentional, "
        "ask the user to approve DIFFGUARD_ALLOW=deleted",
    ]


def test_realistic_agent_diff_trips_every_rule(project, run):
    project.stage("test_app.py", TEST_AFTER)
    project.stage("helpers.py", "value = 1\n" * 300)
    project.stage("requirements.txt", "requests==2.32.0\n")

    code, out, _ = run("check", "--staged")

    assert code == 1
    assert "3 violations in staged changes" in out
    assert "\n[budget] diff changes 302 lines" in out
    assert "\n[deleted] test_app.py: " in out
    assert "\n[deps] requirements.txt:1: new dependency `requests`" in out
    assert "DIFFGUARD_ALLOW=budget,deleted,deps" in out


# check: diff sources


def test_staged_is_the_default_and_ignores_unstaged_edits(project, run):
    project.write("test_app.py", TEST_AFTER)

    assert run("check")[0] == 0
    assert run("check", "--staged")[0] == 0

    code, out, _ = run("check", "--unstaged")
    assert code == 1
    assert "in unstaged changes" in out


def test_base_checks_commits_since_the_fork(project, run):
    project.git("switch", "--quiet", "--create", "feature")
    project.commit({"test_app.py": TEST_AFTER})

    code, out, _ = run("check", "--base", "main")

    assert code == 1
    assert "in changes since main" in out
    assert run("check")[0] == 0


def test_check_works_from_a_subdirectory(project, run, monkeypatch):
    project.write(".diffguard.json", '{"max_lines": 0}')
    project.stage("pkg/app.py", "x = 1\n")
    monkeypatch.chdir(project.path / "pkg")

    code, out, _ = run("check")

    assert code == 1
    assert "pkg/app.py (1)" in out


# check: bypass


def test_bypass_skips_the_named_rule_and_says_so(project, run, monkeypatch):
    project.stage("test_app.py", TEST_AFTER)
    monkeypatch.setenv("DIFFGUARD_ALLOW", "deleted")

    code, out, _ = run("check")

    assert code == 0
    assert out.splitlines()[0] == "[BYPASSED] deleted: not checked (DIFFGUARD_ALLOW)"


def test_bypass_all_does_not_claim_a_pass(project, run, monkeypatch):
    project.stage("test_app.py", TEST_AFTER)
    monkeypatch.setenv("DIFFGUARD_ALLOW", "all")

    code, out, _ = run("check")

    assert code == 0
    assert "[BYPASSED] budget, deleted, deps" in out
    assert "nothing was checked" in out
    assert "diffguard: passed" not in out


def test_advice_keeps_rules_that_are_already_bypassed(project, run, monkeypatch):
    project.stage("test_app.py", TEST_AFTER)
    monkeypatch.setenv("DIFFGUARD_ALLOW", "deps")

    code, out, _ = run("check")

    assert code == 1
    assert out.rstrip().endswith("DIFFGUARD_ALLOW=deleted,deps")


# check: errors


def test_outside_a_repository_is_an_error(tmp_path, monkeypatch, run):
    monkeypatch.chdir(tmp_path)

    code, out, err = run("check")

    assert (code, out) == (2, "")
    assert err == "diffguard: error: not inside a git working tree\n"


def test_unknown_base_is_an_error(project, run):
    code, _, err = run("check", "--base", "no-such-branch")

    assert code == 2
    assert err.startswith("diffguard: error: git diff failed")


def test_invalid_config_is_an_error(project, run):
    project.write(".diffguard.json", '{"max_line": 10}')

    code, _, err = run("check")

    assert code == 2
    assert "unknown key" in err


def test_unknown_bypass_name_is_an_error(project, run, monkeypatch):
    monkeypatch.setenv("DIFFGUARD_ALLOW", "budgets")

    code, _, err = run("check")

    assert code == 2
    assert "unknown rule in DIFFGUARD_ALLOW: budgets" in err


@pytest.mark.parametrize(
    "argv",
    [
        (),
        ("nonsense",),
        ("check", "--staged", "--unstaged"),
        ("check", "--unstaged", "--base", "main"),
        ("check", "--base", ""),
        ("check", "--base"),
        ("check", "--unstage"),
    ],
)
def test_bad_usage_exits_2(run, argv):
    code, out, err = run(*argv)

    assert (code, out) == (2, "")
    assert "usage: diffguard" in err


def test_version(run):
    assert run("--version")[:2] == (0, f"diffguard {__version__}\n")


# demo


def test_demo_shows_every_rule_without_needing_a_repository(
    tmp_path, monkeypatch, run
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DIFFGUARD_ALLOW", "all")  # The demo ignores the bypass.

    before = list(tmp_path.iterdir())

    code, out, err = run("demo")

    assert (code, err) == (0, "")
    assert list(tmp_path.iterdir()) == before
    assert {v.rule for v in demo_report().violations} == set(RULES)
    for rule in RULES:
        assert f"\n[{rule}] " in out
    assert "[deps] package.json:4: new dependency `dayjs`" in out


# formatter


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_color_needs_a_terminal(monkeypatch):
    monkeypatch.setenv("TERM", "xterm")

    assert use_color(Terminal())
    assert not use_color(io.StringIO())


@pytest.mark.parametrize(("name", "value"), [("NO_COLOR", "1"), ("TERM", "dumb")])
def test_color_can_be_turned_off(monkeypatch, name, value):
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv(name, value)

    assert not use_color(Terminal())


def test_color_only_adds_escape_codes():
    report = Report((Violation("deps", "package.json", 3, "unused"),), ("budget",))

    plain = format_report(report, [], "staged changes")
    colored = format_report(report, [], "staged changes", color=True)

    assert "\033[" not in plain
    assert "\033[1;31m[deps]\033[0m \033[1mpackage.json:3\033[0m: unused" in colored


def test_untrusted_text_cannot_forge_lines_or_control_the_terminal():
    violation = Violation("deps", "a\n[budget] fake", None, "x\033[2Jy")

    out = format_report(Report((violation,), ()), [], "staged changes")

    assert "\033" not in out
    assert "[deps] a\\n[budget] fake: x\\x1b[2Jy" in out.splitlines()


# the real process


def test_exit_code_survives_an_unencodable_terminal(repo):
    repo.commit({"test_app.py": 'assert name == "é"\n'})
    repo.stage("test_app.py", "")
    env = {**os.environ, "PYTHONPATH": str(SOURCE), "PYTHONIOENCODING": "ascii"}

    result = subprocess.run(
        [sys.executable, "-m", "diffguard", "check"],
        cwd=repo.path,
        env=env,
        capture_output=True,
    )

    assert (result.returncode, result.stderr) == (1, b"")
    assert rb'assert name == "\xe9"' in result.stdout
