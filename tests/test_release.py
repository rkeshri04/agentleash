"""Version stamping: pyproject.toml is the only place a version is typed."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import shutil
import sys
import urllib.error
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
