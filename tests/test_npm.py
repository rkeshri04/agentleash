"""The npm launcher: runner choice, pass-through of args and exit codes, and bundling."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import test_release as release_tests

release = release_tests.release
ROOT = release_tests.ROOT
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(
    NODE is None or sys.platform == "win32", reason="needs node and a POSIX shell for stub executables"
)


@pytest.fixture
def package(tmp_path: Path) -> Path:
    """A copy of the npm package with the Python source bundled in."""
    pkg = tmp_path / "pkg"
    shutil.copytree(ROOT / "packaging" / "npm", pkg, ignore=shutil.ignore_patterns("python"))
    shutil.copytree(
        ROOT / "src" / "agentleash", pkg / "python" / "agentleash", ignore=shutil.ignore_patterns("__pycache__")
    )
    return pkg


def stub(bin_dir: Path, name: str, body: str) -> None:
    bin_dir.mkdir(exist_ok=True)
    path = bin_dir / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def launch(package: Path, args: list[str], path_dirs: list[Path], **env: str):
    environ = {
        # Node is run by absolute path; its own directory must stay off PATH, where
        # CI runners keep a real pipx that would shadow the "no pipx" cases.
        "PATH": os.pathsep.join(map(str, path_dirs)),
        "HOME": str(package),
    }
    environ.update(env)
    return subprocess.run(
        [NODE, str(package / "bin" / "agentleash.js"), *args],
        capture_output=True, text=True, env=environ, cwd=package,
    )


def python_dir(tmp_path: Path) -> Path:
    """A PATH entry exposing only the test interpreter as python3 (and git, for check)."""
    bin_dir = tmp_path / "py"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "python3").symlink_to(sys.executable)
    (bin_dir / "git").symlink_to(shutil.which("git"))
    return bin_dir


def test_bundled_python_runs_the_cli(package: Path, tmp_path: Path):
    result = launch(package, ["--version"], [python_dir(tmp_path)])
    assert result.returncode == 0
    assert result.stdout.strip() == f"agentleash {release.read_project_version()}"


def test_demo_output_and_no_color_pass_through(package: Path, tmp_path: Path):
    plain = launch(package, ["demo"], [python_dir(tmp_path)], NO_COLOR="1")
    assert plain.returncode == 0
    assert "\x1b[" not in plain.stdout


def test_exit_codes_pass_through(package: Path, tmp_path: Path):
    outside_git = tmp_path / "plain"
    outside_git.mkdir()
    result = subprocess.run(
        [NODE, str(package / "bin" / "agentleash.js"), "check"],
        capture_output=True, text=True, cwd=outside_git,
        env={"PATH": str(python_dir(tmp_path)), "GIT_CEILING_DIRECTORIES": str(tmp_path)},
    )
    assert result.returncode == 2


@pytest.mark.parametrize("code", [0, 1, 2, 7])
def test_uvx_exit_codes_and_arguments_pass_through(package: Path, tmp_path: Path, code: int):
    bin_dir = tmp_path / "bin"
    stub(bin_dir, "uvx", f'echo "$@"\necho oops >&2\nexit {code}')
    result = launch(package, ["check", "--base", "main"], [bin_dir])
    assert result.returncode == code
    version = json.loads((package / "package.json").read_text())["version"]
    assert result.stdout.strip() == f"--from agentleash-cli=={version} agentleash check --base main"
    assert result.stderr.strip() == "oops"


def test_uvx_preferred_over_pipx_and_python(package: Path, tmp_path: Path):
    bin_dir = tmp_path / "bin"
    stub(bin_dir, "uvx", "echo uvx")
    stub(bin_dir, "pipx", "echo pipx")
    result = launch(package, [], [bin_dir, python_dir(tmp_path)])
    assert result.stdout.strip() == "uvx"


def test_pipx_used_when_uvx_missing(package: Path, tmp_path: Path):
    bin_dir = tmp_path / "bin"
    stub(bin_dir, "pipx", 'echo "$@"')
    result = launch(package, ["demo"], [bin_dir, python_dir(tmp_path)])
    assert result.stdout.split()[:2] == ["run", "--spec"]
    assert result.stdout.split()[-2:] == ["agentleash", "demo"]


def test_stdin_is_forwarded(package: Path, tmp_path: Path):
    bin_dir = tmp_path / "bin"
    stub(bin_dir, "uvx", "/bin/cat")
    result = subprocess.run(
        [NODE, str(package / "bin" / "agentleash.js")],
        input="hook payload", capture_output=True, text=True,
        env={"PATH": str(bin_dir)},
    )
    assert result.stdout == "hook payload"


def test_runner_override_skips_uvx(package: Path, tmp_path: Path):
    bin_dir = tmp_path / "bin"
    stub(bin_dir, "uvx", "echo uvx")
    result = launch(package, ["--version"], [bin_dir, python_dir(tmp_path)], AGENTLEASH_RUNNER="python")
    assert result.stdout.startswith("agentleash ")


def test_unknown_runner_override_exits_2(package: Path):
    result = launch(package, [], [], AGENTLEASH_RUNNER="npx")
    assert result.returncode == 2
    assert "AGENTLEASH_RUNNER" in result.stderr


def test_forced_runner_that_is_missing_exits_2(package: Path):
    result = launch(package, [], [], AGENTLEASH_RUNNER="pipx")
    assert result.returncode == 2
    assert "pipx" in result.stderr


def test_no_python_prints_guidance_and_exits_2(package: Path):
    result = launch(package, ["check"], [])
    assert result.returncode == 2
    assert "Python 3.10+ was not found" in result.stderr
    assert "uv" in result.stderr


def test_old_python_guard_exits_2_with_guidance(package: Path):
    program = subprocess.run(
        [NODE, "-e", "process.stdout.write(require('./bin/agentleash.js').pythonProgram([99, 0]))"],
        capture_output=True, text=True, cwd=package,
    ).stdout
    result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, cwd=package)
    assert result.returncode == 2
    assert "Python 99.0+ is required" in result.stderr


def test_signal_death_maps_to_shell_convention(package: Path, tmp_path: Path):
    bin_dir = tmp_path / "bin"
    stub(bin_dir, "uvx", "kill -TERM $$")
    assert launch(package, [], [bin_dir]).returncode == 143


def test_bundle_copies_source_without_caches(tmp_path: Path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    shutil.copytree(ROOT / "src" / "agentleash", root / "src" / "agentleash", ignore=shutil.ignore_patterns("__pycache__"))
    (root / "src" / "agentleash" / "__pycache__").mkdir()
    (root / "src" / "agentleash" / "__pycache__" / "x.pyc").write_bytes(b"")
    (root / "packaging" / "npm").mkdir(parents=True)
    (root / "README.md").write_text("r")
    (root / "LICENSE").write_text("l")
    stale = root / "packaging" / "npm" / "python" / "stale.py"
    stale.parent.mkdir()
    stale.write_text("")

    npm = release.bundle_npm(root)

    assert (npm / "python" / "agentleash" / "__main__.py").is_file()
    assert not (npm / "python" / "agentleash" / "__pycache__").exists()
    assert not stale.exists()
    assert (npm / "README.md").read_text() == "r"


def test_manifest_is_publishable():
    manifest = json.loads((ROOT / "packaging" / "npm" / "package.json").read_text())
    assert manifest["name"] == "agentleash-cli"
    assert "private" not in manifest
    assert manifest["bin"] == {"agentleash": "bin/agentleash.js"}
    assert "python" in manifest["files"]
