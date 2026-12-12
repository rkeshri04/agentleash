"""Shell completion scripts: they match the real parser and work in the shells."""

from __future__ import annotations

import argparse
import shutil
import subprocess

import pytest

from agentleash.cli import _build_parser, main
from agentleash.completions import COMMANDS, GLOBAL_FLAGS, SHELLS, render


def test_table_matches_the_parser():
    parser = _build_parser()
    commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    visible = {c.dest: c.help for c in commands._choices_actions}

    assert {name: help_ for name, (help_, _) in COMMANDS.items()} == visible
    for name, (_, flags) in COMMANDS.items():
        options = {
            option
            for action in commands.choices[name]._actions
            for option in action.option_strings
            if option.startswith("--") and option != "--help"
        }
        assert set(flags) == options, name
    assert set(GLOBAL_FLAGS) == {
        option for a in parser._actions for option in a.option_strings if option.startswith("--")
    }


def test_descriptions_are_safe_inside_single_quotes():
    texts = [h for h, _ in COMMANDS.values()]
    texts += [d for _, flags in COMMANDS.values() for d in flags.values()]
    assert not [t for t in texts if "'" in t]


@pytest.mark.parametrize("shell", SHELLS)
def test_command_prints_the_script(shell, capsys):
    assert main(["completions", shell]) == 0

    out = capsys.readouterr().out
    assert out == render(shell)
    assert "agentleash" in out and "doctor" in out and "json" in out


def test_unknown_shell_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as error:
        main(["completions", "powershell"])
    assert error.value.code == 2


def _shell(binary: str, *args: str, script: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run([binary, *args], input=script, capture_output=True, text=True)


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
class TestBash:
    def complete(self, words: list[str], tmp_path, cwd=None) -> list[str]:
        script = tmp_path / "completion.bash"
        script.write_text(render("bash"))
        quoted = " ".join(f"'{w}'" for w in words)
        probe = (
            f"source {script}\n"
            f"COMP_WORDS=({quoted}); COMP_CWORD=$(({len(words)} - 1))\n"
            "_agentleash\n"
            'printf "%s\\n" "${COMPREPLY[@]}"\n'
        )
        result = subprocess.run(
            ["bash", "-c", probe], capture_output=True, text=True, cwd=cwd, check=True
        )
        return result.stdout.split()

    def test_syntax(self, tmp_path):
        script = tmp_path / "completion.bash"
        script.write_text(render("bash"))
        assert _shell("bash", "-n", str(script)).returncode == 0

    def test_completes_commands(self, tmp_path):
        assert self.complete(["agentleash", "d"], tmp_path) == ["demo", "doctor"]
        assert self.complete(["agentleash", "c"], tmp_path) == ["check", "completions"]

    def test_completes_check_flags(self, tmp_path):
        assert self.complete(["agentleash", "check", "--j"], tmp_path) == ["--json"]
        assert "--base" in self.complete(["agentleash", "check", "--"], tmp_path)

    def test_completes_shells(self, tmp_path):
        assert self.complete(["agentleash", "completions", "z"], tmp_path) == ["zsh"]

    def test_completes_branches_after_base(self, repo, tmp_path):
        repo.commit({"a.txt": "a"})
        repo.git("branch", "feature-x")

        reply = self.complete(["agentleash", "check", "--base", "feat"], tmp_path, cwd=repo.path)

        assert reply == ["feature-x"]

    def test_no_branches_outside_a_repository(self, tmp_path):
        assert self.complete(["agentleash", "check", "--base", ""], tmp_path, cwd=tmp_path) == []


@pytest.mark.skipif(not shutil.which("zsh"), reason="needs zsh")
def test_zsh_syntax(tmp_path):
    script = tmp_path / "_agentleash"
    script.write_text(render("zsh"))
    result = _shell("zsh", "-n", str(script))
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not shutil.which("fish"), reason="needs fish")
def test_fish_syntax(tmp_path):
    script = tmp_path / "agentleash.fish"
    script.write_text(render("fish"))
    result = _shell("fish", "--no-execute", str(script))
    assert result.returncode == 0, result.stderr
