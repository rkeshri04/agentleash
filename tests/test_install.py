"""install.sh: method choice, safety and PATH guidance, with stub installers on a private PATH."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "install.sh"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="install.sh is for POSIX shells")

# Each installer stub logs its arguments and, unless FAKE_FAIL is set, drops a working
# agentleash into $FAKE_BIN. Only shell builtins are used, plus chmod linked into the stub dir.
INSTALLER = """#!/bin/sh
echo "{name} $*" >> "$FAKE_LOG"
[ -n "${{FAKE_FAIL:-}}" ] && exit 1
printf '#!/bin/sh\\necho "agentleash 9.9.9"\\n' > "$FAKE_BIN/agentleash"
chmod +x "$FAKE_BIN/agentleash"
"""

# python3 answers the 3.10+ probe and the user-scripts-dir query, and otherwise acts as pip.
PYTHON = """#!/bin/sh
case "$*" in
  *version_info*) exit "${FAKE_PYTHON_STATUS:-0}" ;;
  *sysconfig*) echo "$FAKE_BIN"; exit 0 ;;
esac
echo "python $*" >> "$FAKE_LOG"
[ -n "${FAKE_FAIL:-}" ] && exit 1
printf '#!/bin/sh\\necho "agentleash 9.9.9"\\n' > "$FAKE_BIN/agentleash"
chmod +x "$FAKE_BIN/agentleash"
"""


class Sandbox:
    def __init__(self, tmp_path: Path) -> None:
        self.stubs = tmp_path / "stubs"
        self.stubs.mkdir()
        self.home = tmp_path / "home"
        self.bin = self.home / ".local" / "bin"
        self.bin.mkdir(parents=True)
        self.log = tmp_path / "log"
        self.log.touch()
        (self.stubs / "chmod").symlink_to(shutil.which("chmod"))

    def tool(self, name: str, body: str | None = None) -> None:
        text = body or INSTALLER.format(name=name)
        path = self.stubs / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def run(self, **env: str) -> subprocess.CompletedProcess[str]:
        full = {
            "PATH": str(self.stubs),
            "HOME": str(self.home),
            "FAKE_LOG": str(self.log),
            "FAKE_BIN": str(self.bin),
            **env,
        }
        return subprocess.run(
            ["/bin/sh", str(SCRIPT)], env=full, capture_output=True, text=True, check=False
        )

    @property
    def commands(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines()


@pytest.fixture
def box(tmp_path: Path) -> Sandbox:
    return Sandbox(tmp_path)


def test_prefers_uv_over_pipx_and_pip(box: Sandbox):
    for name in ("uv", "pipx"):
        box.tool(name)
    box.tool("python3", PYTHON)
    result = box.run()
    assert result.returncode == 0, result.stderr
    assert box.commands == ["uv tool install --force agentleash-cli"]


def test_falls_back_to_pipx_then_pip(box: Sandbox):
    box.tool("pipx")
    box.tool("python3", PYTHON)
    assert box.run().returncode == 0
    assert box.commands == ["pipx install --force agentleash-cli"]

    (box.stubs / "pipx").unlink()
    assert box.run().returncode == 0
    assert box.commands[-1] == "python -m pip install --user --upgrade agentleash-cli"


def test_pip_path_uses_python_when_python3_is_missing(box: Sandbox):
    box.tool("python", PYTHON)
    assert box.run().returncode == 0
    assert box.commands == ["python -m pip install --user --upgrade agentleash-cli"]


def test_python_older_than_3_10_is_not_used(box: Sandbox):
    box.tool("python3", PYTHON)
    result = box.run(FAKE_PYTHON_STATUS="1")
    assert result.returncode == 1
    assert "none of uv, pipx or Python 3.10+" in result.stderr
    assert box.commands == []


def test_nothing_to_install_with_explains_the_fix(box: Sandbox):
    result = box.run()
    assert result.returncode == 1
    assert "astral.sh/uv" in result.stderr


def test_version_pin_and_package_override(box: Sandbox):
    box.tool("uv")
    assert box.run(AGENTLEASH_VERSION="1.2.0").returncode == 0
    assert box.run(AGENTLEASH_VERSION="1.2.0", AGENTLEASH_PACKAGE="/tmp/a.whl").returncode == 0
    assert box.commands == [
        "uv tool install --force agentleash-cli==1.2.0",
        "uv tool install --force /tmp/a.whl",
    ]


def test_dry_run_prints_the_command_and_installs_nothing(box: Sandbox):
    box.tool("uv")
    result = box.run(AGENTLEASH_DRY_RUN="1")
    assert result.returncode == 0
    assert "uv tool install --force agentleash-cli" in result.stdout
    assert box.commands == []
    assert not (box.bin / "agentleash").exists()


def test_forced_method_must_exist_and_be_known(box: Sandbox):
    box.tool("uv")
    missing = box.run(AGENTLEASH_METHOD="pipx")
    assert missing.returncode == 2 and "pipx is not installed" in missing.stderr
    unknown = box.run(AGENTLEASH_METHOD="conda")
    assert unknown.returncode == 2 and "must be uv, pipx or pip" in unknown.stderr
    assert box.commands == []


def test_forced_method_overrides_the_default(box: Sandbox):
    for name in ("uv", "pipx"):
        box.tool(name)
    assert box.run(AGENTLEASH_METHOD="pipx").returncode == 0
    assert box.commands == ["pipx install --force agentleash-cli"]


def test_failed_install_exits_1_and_reports_nothing_installed(box: Sandbox):
    box.tool("uv")
    result = box.run(FAKE_FAIL="1")
    assert result.returncode == 1
    assert "install command failed" in result.stderr
    assert "agentleash 9.9.9" not in result.stdout


def test_reports_the_version_and_warns_when_not_on_path(box: Sandbox):
    box.tool("uv")
    result = box.run()
    assert "agentleash 9.9.9" in result.stdout
    assert f"{box.bin} is not on your PATH" in result.stdout
    assert "uv tool update-shell" in result.stdout


def test_no_path_warning_when_command_is_already_reachable(box: Sandbox):
    box.tool("uv")
    box.run()  # drops the fake command into box.bin
    result = box.run(PATH=f"{box.stubs}{os.pathsep}{box.bin}")
    assert result.returncode == 0
    assert "not on your PATH" not in result.stdout


def test_install_scripts_never_use_sudo():
    for name in ("install.sh", "install.ps1"):
        code = [
            line for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        ]
        assert not any("sudo" in line for line in code), name


def test_script_is_valid_posix_sh():
    result = subprocess.run(["/bin/sh", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
