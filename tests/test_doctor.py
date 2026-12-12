"""agentleash doctor: what it checks, the fix it prints, and its exit codes."""

from __future__ import annotations

import pytest

from agentleash.cli import main

TEST_BEFORE = "def test_total():\n    assert add(1, 2) == 3\n"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("AGENTLEASH_ALLOW", "NO_COLOR"):
        monkeypatch.delenv(name, raising=False)
    # Whether the developer has agentleash installed must not change the result.
    monkeypatch.setattr("agentleash.doctor.shutil.which", lambda name: "/bin/agentleash")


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


def problems(out: str) -> list[str]:
    return [line.split("]")[1].split(":")[0].strip() for line in out.splitlines() if line.startswith("[problem]")]


def test_healthy_after_init(project, run):
    run("init")

    code, out, err = run("doctor")

    assert (code, err) == (0, "")
    assert "[problem]" not in out
    assert out.rstrip().endswith("agentleash doctor: healthy")
    for name in ("git", "python", "command", "config", "pre-commit", "claude-hooks"):
        assert f"[ok] {name}:" in out


def test_fresh_repository_reports_every_missing_piece_with_a_fix(project, run):
    code, out, _ = run("doctor")

    assert code == 1
    assert problems(out) == ["config", "pre-commit", "claude-hooks"]
    assert out.count("fix: run `agentleash init`") == 3
    assert out.rstrip().endswith("agentleash doctor: 3 problems found")


def test_doctor_changes_nothing(project, run):
    before = sorted(p.name for p in project.path.iterdir())

    run("doctor")

    assert sorted(p.name for p in project.path.iterdir()) == before


def test_outside_a_repository_is_a_git_error(tmp_path, monkeypatch, run):
    monkeypatch.chdir(tmp_path)

    code, out, err = run("doctor")

    assert (code, out) == (2, "")
    assert "not inside a git working tree" in err


def test_command_missing_from_path(project, run, monkeypatch):
    run("init")
    monkeypatch.setattr("agentleash.doctor.shutil.which", lambda name: None)

    code, out, _ = run("doctor")

    assert code == 1
    assert problems(out) == ["command"]
    assert "pipx install agentleash-cli" in out


def test_broken_config_shows_the_error(project, run):
    run("init")
    (project.path / ".agentleash.json").write_text('{"rules": {"nope": "block"}}')

    code, out, _ = run("doctor")

    assert code == 1
    assert problems(out) == ["config"]
    assert "unknown rule" in out
    assert "fix: edit .agentleash.json" in out


def test_hook_that_git_would_skip_is_found(project, run):
    run("init")
    (project.path / ".git/hooks/pre-commit").chmod(0o644)

    code, out, _ = run("doctor")

    assert code == 1
    assert "not executable" in out
    assert "fix: run `chmod +x .git/hooks/pre-commit`" in out


def test_partly_installed_claude_hooks_name_the_missing_ones(project, run):
    run("init")
    settings = project.path / ".claude/settings.json"
    settings.write_text(settings.read_text().replace("agentleash hook stop", "echo"))

    code, out, _ = run("doctor")

    assert code == 1
    assert "is missing the stop hook(s)" in out


@pytest.mark.parametrize("text", ["{not json", "[]", '{"hooks": []}'])
def test_unusable_claude_settings_are_a_problem_not_a_crash(project, run, text):
    run("init")
    (project.path / ".claude/settings.json").write_text(text)

    code, out, err = run("doctor")

    assert (code, err) == (1, "")
    assert problems(out) == ["claude-hooks"]


def test_lefthook_config_must_mention_agentleash(project, run):
    run("init")
    (project.path / ".git/hooks/pre-commit").unlink()
    (project.path / "lefthook.yml").write_text("pre-commit:\n  commands: {}\n")

    code, out, _ = run("doctor")

    assert code == 1
    assert "lefthook runs your commit hook and lefthook.yml does not mention agentleash" in out

    (project.path / "lefthook.yml").write_text("pre-commit:\n  commands:\n    agentleash:\n")
    assert run("doctor")[0] == 0


def test_output_is_one_line_per_finding_even_for_hostile_text(project, run):
    run("init")
    (project.path / ".agentleash.json").write_text('{"rules": {"x\\u001b[2Jy": "block"}}')

    _, out, _ = run("doctor")

    assert "\x1b" not in out
