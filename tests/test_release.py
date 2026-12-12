"""Version stamping: pyproject.toml is the only place a version is typed."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import shutil
import subprocess
import sys
import urllib.error
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("release_tool", ROOT / "tools" / "release.py")
release = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = release
spec.loader.exec_module(release)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    shutil.copy(ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    for target in release.TARGETS:
        dest = tmp_path / target.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / target.path, dest)
    return tmp_path


def set_version(tree: Path, version: str) -> None:
    path = tree / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace(f'version = "{release.read_project_version(tree)}"', f'version = "{version}"', 1),
        encoding="utf-8",
    )


def test_repository_is_in_sync():
    assert release.check(ROOT, None) == []


def test_check_reports_every_drifted_file(tree: Path):
    set_version(tree, "9.9.9")
    problems = release.check(tree, None)
    assert len(problems) == len(release.TARGETS)
    assert all("expected 9.9.9" in p for p in problems)


def test_stamp_fixes_drift_and_is_idempotent(tree: Path):
    set_version(tree, "2.3.4")
    assert len(release.stamp(tree)) == len(release.TARGETS)
    assert release.check(tree, "v2.3.4") == []
    assert release.stamp(tree) == []


def test_stamp_touches_only_the_version(tree: Path):
    formula = tree / "packaging/homebrew/agentleash-cli.rb"
    before = formula.read_text(encoding="utf-8")
    current = release.read_project_version(tree)
    set_version(tree, "2.3.4")
    release.stamp(tree)
    assert formula.read_text(encoding="utf-8") == before.replace(
        f"agentleash_cli-{current}.tar.gz", "agentleash_cli-2.3.4.tar.gz"
    )


def test_prerelease_maps_to_semver_for_npm_only(tree: Path):
    set_version(tree, "1.2.0rc1")
    release.stamp(tree)
    assert '"version": "1.2.0-rc.1"' in (tree / "packaging/npm/package.json").read_text(encoding="utf-8")
    assert '"version": "1.2.0rc1"' in (tree / "packaging/scoop/agentleash-cli.json").read_text(encoding="utf-8")
    assert release.check(tree, "v1.2.0rc1") == []


def test_tag_must_match_version(tree: Path):
    problems = release.check(tree, "v0.0.1")
    assert len(problems) == 1 and "does not match" in problems[0]


@pytest.mark.parametrize("version", ["1.0", "1.0.0.dev1", "v1.0.0", "1.0.0-rc.1"])
def test_unsupported_versions_are_rejected(tree: Path, version: str):
    set_version(tree, version)
    with pytest.raises(SystemExit):
        release.read_project_version(tree)


def test_missing_version_marker_is_an_error(tree: Path):
    (tree / "packaging/npm/package.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit):
        release.check(tree, None)


def test_main_exit_codes(capsys):
    assert release.main(["version"]) == 0
    assert capsys.readouterr().out.strip() == release.read_project_version()
    assert release.main(["check"]) == 0
    assert release.main(["check", "--tag", "v0.0.1"]) == 1
    assert "does not match" in capsys.readouterr().err


@pytest.fixture
def sdist(tree: Path) -> Path:
    path = tree / f"agentleash_cli-{release.read_project_version(tree)}.tar.gz"
    path.write_bytes(b"sdist bytes")
    return path


def formula_with(tree: Path, text: str) -> None:
    (tree / release.FORMULA).write_text(text, encoding="utf-8")


def test_formula_gets_the_sdist_checksum_and_nothing_else(tree: Path, sdist: Path):
    template = (tree / release.FORMULA).read_text(encoding="utf-8")
    rendered = release.render_formula(tree, sdist)
    digest = hashlib.sha256(b"sdist bytes").hexdigest()
    assert rendered == template.replace("0" * 64, digest)


def test_formula_url_override(tree: Path, sdist: Path):
    url = "https://files.pythonhosted.org/packages/ab/cd/agentleash_cli-1\\2.tar.gz"
    rendered = release.render_formula(tree, sdist, url=url)
    assert f'  url "{url}"' in rendered


def test_formula_rejects_an_sdist_for_another_version(tree: Path):
    stale = tree / "agentleash_cli-0.0.1.tar.gz"
    stale.write_bytes(b"x")
    with pytest.raises(SystemExit, match="not the sdist"):
        release.render_formula(tree, stale)


def test_formula_fails_loudly_when_the_template_changes_shape(tree: Path, sdist: Path):
    formula_with(tree, 'class AgentleashCli < Formula\n  url "u"\nend\n')
    with pytest.raises(SystemExit, match="exactly one match"):
        release.render_formula(tree, sdist)


def test_formula_installs_into_a_virtualenv_with_no_resources():
    text = (ROOT / release.FORMULA).read_text(encoding="utf-8")
    assert "include Language::Python::Virtualenv" in text
    assert "virtualenv_install_with_resources" in text
    assert "resource " not in text


class FakePyPI:
    def __init__(self, payloads: list):
        self.payloads = payloads
        self.calls = 0

    def __call__(self, url, timeout):
        payload = self.payloads[min(self.calls, len(self.payloads) - 1)]
        self.calls += 1
        if isinstance(payload, Exception):
            raise payload
        return io.BytesIO(json.dumps(payload).encode())


def pypi_files(sha: str) -> dict:
    return {"urls": [
        {"packagetype": "bdist_wheel", "url": "https://x/wheel", "digests": {"sha256": "w"}},
        {"packagetype": "sdist", "url": "https://x/sdist", "digests": {"sha256": sha}},
    ]}


def test_pypi_url_is_the_sdist_with_the_matching_checksum(monkeypatch):
    monkeypatch.setattr(release.urllib.request, "urlopen", FakePyPI([pypi_files("abc")]))
    assert release.pypi_sdist_url("1.0.0", "abc", delay=0) == "https://x/sdist"


def test_pypi_url_waits_for_the_upload_to_appear(monkeypatch):
    fake = FakePyPI([urllib.error.URLError("404"), pypi_files("other"), pypi_files("abc")])
    monkeypatch.setattr(release.urllib.request, "urlopen", fake)
    assert release.pypi_sdist_url("1.0.0", "abc", delay=0) == "https://x/sdist"
    assert fake.calls == 3


def test_pypi_url_refuses_a_different_sdist(monkeypatch):
    monkeypatch.setattr(release.urllib.request, "urlopen", FakePyPI([pypi_files("other")]))
    with pytest.raises(SystemExit, match="different sdist"):
        release.pypi_sdist_url("1.0.0", "abc", attempts=2, delay=0)


def test_semver_flag_prints_the_npm_form(tree: Path, capsys):
    set_version(tree, "1.2.0rc1")
    assert release.to_semver(release.read_project_version(tree)) == "1.2.0-rc.1"
    assert release.main(["version", "--semver"]) == 0
    assert capsys.readouterr().out.strip() == release.to_semver(release.read_project_version())


# --- zipapp and Windows zip -------------------------------------------------


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> tuple[Path, Path]:
    out = tmp_path_factory.mktemp("pyz")
    pyz = release.build_pyz(release.ROOT, out)
    return pyz, release.build_windows_zip(release.ROOT, pyz, out)


def run_pyz(pyz: Path, *args: str, cwd: Path) -> "subprocess.CompletedProcess[str]":
    return subprocess.run([sys.executable, str(pyz), *args], cwd=cwd, capture_output=True, text=True)


def test_pyz_reports_the_version_and_runs_the_demo(built, tmp_path: Path):
    pyz, _ = built
    assert pyz.name == f"agentleash-{release.read_project_version()}.pyz"
    assert run_pyz(pyz, "--version", cwd=tmp_path).stdout.strip() == f"agentleash {release.read_project_version()}"
    assert run_pyz(pyz, "demo", cwd=tmp_path).returncode == 0


def test_pyz_passes_the_exit_code_through(built, tmp_path: Path):
    # Outside a repository `check` exits 2; the default zipapp entry point would turn that into 0.
    result = run_pyz(built[0], "check", cwd=tmp_path)
    assert result.returncode == 2
    assert "git" in result.stderr


def test_pyz_has_a_shebang_and_only_package_sources(built):
    pyz, _ = built
    assert pyz.read_bytes().startswith(b"#!/usr/bin/env python3\n")
    names = zipfile.ZipFile(pyz).namelist()
    assert "__main__.py" in names and "agentleash/cli.py" in names
    assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_pyz_is_executable(built):
    assert built[0].stat().st_mode & 0o111 == 0o111


def test_pyz_is_byte_for_byte_reproducible(built, tmp_path: Path):
    again = release.build_pyz(release.ROOT, tmp_path)
    assert again.read_bytes() == built[0].read_bytes()


def test_pyz_refuses_an_old_python(tmp_path: Path):
    old = "import sys; sys.version_info = (3, 9, 0, 'final', 0); exec(compile(%r, 'main', 'exec'))" % release.PYZ_MAIN
    result = subprocess.run([sys.executable, "-c", old], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 2
    assert "Python 3.10 or newer is required (this is 3.9)" in result.stderr


def test_windows_zip_holds_the_zipapp_and_a_crlf_launcher(built):
    pyz, archive = built
    assert archive.name == f"agentleash-{release.read_project_version()}-windows.zip"
    with zipfile.ZipFile(archive) as z:
        assert sorted(z.namelist()) == ["agentleash.cmd", "agentleash.pyz"]
        assert z.read("agentleash.pyz") == pyz.read_bytes()
        launcher = z.read("agentleash.cmd")
    assert b"\r\n" in launcher and b"\n" not in launcher.replace(b"\r\n", b"")
    assert b'"%~dp0agentleash.pyz" %*' in launcher


def test_windows_zip_is_reproducible(built, tmp_path: Path):
    assert release.build_windows_zip(release.ROOT, built[0], tmp_path).read_bytes() == built[1].read_bytes()


# --- Scoop, winget and AUR files --------------------------------------------


@pytest.fixture
def archive(tree: Path) -> Path:
    path = tree / f"agentleash-{release.read_project_version(tree)}-windows.zip"
    path.write_bytes(b"zip bytes")
    return path


ZIP_DIGEST = hashlib.sha256(b"zip bytes").hexdigest()


def test_scoop_manifest_points_at_the_release_zip(tree: Path, archive: Path):
    manifest = json.loads(release.render_scoop(tree, archive))
    version = release.read_project_version(tree)
    assert manifest["url"] == f"{release.RELEASE_DOWNLOAD}/v{version}/{archive.name}"
    assert manifest["hash"] == ZIP_DIGEST
    assert manifest["version"] == version
    assert manifest["bin"] == "agentleash.cmd" and manifest["depends"] == "python"


def test_scoop_url_override(tree: Path, archive: Path):
    assert json.loads(release.render_scoop(tree, archive, url="http://127.0.0.1:8000/a.zip"))["url"] == "http://127.0.0.1:8000/a.zip"


def test_windows_zip_for_another_version_is_refused(tree: Path):
    stale = tree / "agentleash-0.0.1-windows.zip"
    stale.write_bytes(b"x")
    with pytest.raises(SystemExit, match="is not agentleash-"):
        release.render_scoop(tree, stale)
    with pytest.raises(SystemExit, match="is not agentleash-"):
        release.render_winget(tree, stale)


def test_winget_manifests_share_one_identifier_and_version(tree: Path, archive: Path):
    files = release.render_winget(tree, archive)
    version = release.read_project_version(tree)
    assert sorted(files) == [
        "rkeshri04.agentleash-cli.installer.yaml",
        "rkeshri04.agentleash-cli.locale.en-US.yaml",
        "rkeshri04.agentleash-cli.yaml",
    ]
    for text in files.values():
        assert "PackageIdentifier: rkeshri04.agentleash-cli\n" in text
        assert f"PackageVersion: {version}\n" in text
        assert "@" not in text.replace("users.noreply", "")


def test_winget_installer_has_the_url_and_checksum(tree: Path, archive: Path):
    installer = release.render_winget(tree, archive)["rkeshri04.agentleash-cli.installer.yaml"]
    version = release.read_project_version(tree)
    assert f'InstallerUrl: "{release.RELEASE_DOWNLOAD}/v{version}/{archive.name}"' in installer
    assert f'InstallerSha256: "{ZIP_DIGEST.upper()}"' in installer
    assert "RelativeFilePath: agentleash.cmd" in installer
    assert "PackageIdentifier: Python.Python" in installer


def test_pkgbuild_gets_the_sdist_checksum_and_pypi_source(tree: Path, sdist: Path):
    text = release.render_pkgbuild(tree, sdist)
    assert f"sha256sums=('{hashlib.sha256(b'sdist bytes').hexdigest()}')" in text
    assert f'source=("{release.PYPI_SOURCE}")' in text
    assert f"pkgver={release.read_project_version(tree)}\n" in text


def test_pkgbuild_source_override_and_wrong_sdist(tree: Path, sdist: Path):
    assert 'source=("agentleash_cli-1.tar.gz")' in release.render_pkgbuild(tree, sdist, url="agentleash_cli-1.tar.gz")
    stale = tree / "agentleash_cli-0.0.1.tar.gz"
    stale.write_bytes(b"x")
    with pytest.raises(SystemExit, match="is not agentleash_cli-"):
        release.render_pkgbuild(tree, stale)


def test_fill_fails_on_a_missing_or_leftover_placeholder():
    assert release.fill("a @X@ b", "t", X="1") == "a 1 b"
    with pytest.raises(SystemExit, match="exactly one @Y@"):
        release.fill("a @X@", "t", Y="1")
    with pytest.raises(SystemExit, match="unfilled placeholder @Z@"):
        release.fill("@X@ @Z@", "t", X="1")
    with pytest.raises(SystemExit, match="exactly one @X@"):
        release.fill("@X@ @X@", "t", X="1")


def test_main_writes_the_new_artifacts(tree: Path, archive: Path, sdist: Path, tmp_path: Path, capsys):
    assert release.main(["pyz", "--out", str(tmp_path / "out")]) == 0
    assert len(list((tmp_path / "out").iterdir())) == 2
    assert release.main(["winget", "--zip", str(archive), "--out", str(tmp_path / "w")]) == 0
    assert len(list((tmp_path / "w").iterdir())) == 3
    capsys.readouterr()
    assert release.main(["scoop", "--zip", str(archive)]) == 0
    assert json.loads(capsys.readouterr().out)["hash"] == ZIP_DIGEST
