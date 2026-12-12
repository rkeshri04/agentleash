"""Files other tools read: the pre-commit hook, the GitHub Action, the nfpm config, the CI sample repo."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agentleash.cli import main

ROOT = Path(__file__).resolve().parent.parent


def text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_pre_commit_hook_runs_check_on_the_staged_change():
    hooks = text(".pre-commit-hooks.yaml")
    assert re.search(r"^- id: agentleash$", hooks, re.M)
    assert re.search(r"^  entry: agentleash check$", hooks, re.M)
    assert re.search(r"^  language: python$", hooks, re.M)
    # check reads the diff, not file names, and must run even when no file matches.
    assert re.search(r"^  pass_filenames: false$", hooks, re.M)
    assert re.search(r"^  always_run: true$", hooks, re.M)


def test_pre_commit_hook_entry_is_the_installed_console_script():
    assert re.search(r'^agentleash = "agentleash\.cli:main"$', text("pyproject.toml"), re.M)


def test_action_is_a_composite_that_runs_check_against_a_base():
    action = text("action.yml")
    assert re.search(r"^  using: composite$", action, re.M)
    for name in ("base", "package", "working-directory"):
        assert re.search(rf"^  {name}:$", action, re.M)
    assert '"$BIN/agentleash" check --base "$base"' in action
    assert "fetch-depth: 0" in action


def test_action_keeps_inputs_out_of_the_shell_script():
    # Inputs reach the scripts through env, so a branch name or package cannot inject shell.
    scripts = "".join(re.findall(r"run: \|\n((?:        .*\n|\n)+)", text("action.yml")))
    assert "agentleash" in scripts, "the pattern no longer finds the run blocks"
    assert "${{" not in scripts


def test_nfpm_requires_python_310_for_both_formats():
    config = text("packaging/nfpm/nfpm.yaml")
    assert "python3 (>= 3.10)" in config and "python3 >= 3.10" in config
    assert "dst: /usr/bin/agentleash" in config
    assert "version_schema: semver" in config


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="needs bash")
class TestSampleRepo:
    @pytest.fixture
    def sample(self, tmp_path: Path) -> Path:
        target = tmp_path / "sample"
        subprocess.run(["bash", str(ROOT / "tools" / "sample_repo.sh"), str(target)], check=True, capture_output=True)
        return target

    def checkout(self, sample: Path, branch: str) -> None:
        subprocess.run(["git", "checkout", "-q", branch], cwd=sample, check=True)

    def test_safe_branch_passes_and_deleted_test_is_blocked(self, sample: Path, monkeypatch):
        monkeypatch.chdir(sample)
        self.checkout(sample, "good")
        assert main(["check", "--base", "main"]) == 0
        self.checkout(sample, "bad")
        assert main(["check", "--base", "main"]) == 1

    def test_refuses_a_directory_that_has_files(self, sample: Path):
        result = subprocess.run(
            ["bash", str(ROOT / "tools" / "sample_repo.sh"), str(sample)], capture_output=True, text=True
        )
        assert result.returncode == 2 and "not empty" in result.stderr
