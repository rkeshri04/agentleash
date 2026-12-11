"""Version stamping: pyproject.toml is the only place a version is typed."""

from __future__ import annotations

import importlib.util
import shutil
import sys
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
