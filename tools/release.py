#!/usr/bin/env python3
"""Keep every packaged version in step with pyproject.toml.

  python3 tools/release.py check [--tag v1.2.3]   fail if any file drifts
  python3 tools/release.py stamp                  rewrite every file to match
  python3 tools/release.py version [--semver]     print the pyproject.toml version
  python3 tools/release.py bundle-npm             copy the Python source into packaging/npm
  python3 tools/release.py formula --sdist FILE   print the Homebrew formula for a built sdist
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# PEP 440 release with an optional a/b/rc pre-release; nothing fancier ships.
PEP440 = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?$")
PRE_NAMES = {"a": "alpha", "b": "beta", "rc": "rc"}


@dataclass(frozen=True)
class Target:
    path: str
    # Matches only the version text, so a substitution cannot touch anything else.
    pattern: re.Pattern[str]
    semver: bool = False


TARGETS = (
    Target("src/agentleash/__init__.py", re.compile(r'(?<=^__version__ = ")[^"]+(?=")', re.M)),
    Target("packaging/npm/package.json", re.compile(r'(?<=^  "version": ")[^"]+(?=")', re.M), semver=True),
    Target("packaging/homebrew/agentleash-cli.rb", re.compile(r"(?<=agentleash_cli-)[^\"/]+?(?=\.tar\.gz)")),
)


def read_project_version(root: Path = ROOT) -> str:
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    section = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    match = re.search(r'^version\s*=\s*"([^"]+)"', section.group(1), re.M) if section else None
    if not match:
        raise SystemExit("pyproject.toml has no [project] version")
    version = match.group(1)
    if not PEP440.match(version):
        raise SystemExit(f"unsupported version {version!r}: use X.Y.Z, optionally with a, b or rc N")
    return version


def to_semver(version: str) -> str:
    """npm needs semver, so 1.2.3rc1 becomes 1.2.3-rc.1."""
    major, minor, patch, pre, number = PEP440.match(version).groups()
    base = f"{major}.{minor}.{patch}"
    return f"{base}-{PRE_NAMES[pre]}.{number}" if pre else base


def expected(target: Target, version: str) -> str:
    return to_semver(version) if target.semver else version


def find_version(target: Target, text: str) -> str:
    matches = target.pattern.findall(text)
    if len(matches) != 1:
        raise SystemExit(f"{target.path}: expected exactly one version, found {len(matches)}")
    return matches[0]


def check(root: Path, tag: str | None) -> list[str]:
    version = read_project_version(root)
    problems = []
    if tag is not None and tag != f"v{version}":
        problems.append(f"tag {tag} does not match pyproject.toml version v{version}")
    for target in TARGETS:
        found = find_version(target, (root / target.path).read_text(encoding="utf-8"))
        want = expected(target, version)
        if found != want:
            problems.append(f"{target.path}: has {found}, expected {want}")
    return problems


def stamp(root: Path) -> list[str]:
    version = read_project_version(root)
    changed = []
    for target in TARGETS:
        path = root / target.path
        text = path.read_text(encoding="utf-8")
        find_version(target, text)
        updated = target.pattern.sub(expected(target, version), text)
        if updated != text:
            path.write_text(updated, encoding="utf-8")
            changed.append(target.path)
    return changed


def bundle_npm(root: Path) -> Path:
    """Copy the Python source, README and LICENSE into the npm package directory."""
    npm = root / "packaging" / "npm"
    dest = npm / "python" / "agentleash"
    if dest.parent.exists():
        shutil.rmtree(dest.parent)
    shutil.copytree(root / "src" / "agentleash", dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("README.md", "LICENSE"):
        shutil.copy(root / name, npm / name)
    return npm


FORMULA = "packaging/homebrew/agentleash-cli.rb"
FORMULA_URL = re.compile(r'(?<=^  url ")[^"]+(?=")', re.M)
FORMULA_SHA = re.compile(r'(?<=^  sha256 ")[0-9a-f]{64}(?=")', re.M)


def pypi_sdist_url(version: str, sha256: str, attempts: int = 12, delay: float = 5.0) -> str:
    """Return the hashed files.pythonhosted.org URL Homebrew wants, once PyPI serves exactly this sdist."""
    api = f"https://pypi.org/pypi/agentleash-cli/{version}/json"
    last = "not published yet"
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(api, timeout=30) as response:
                files = json.load(response)["urls"]
        except OSError as error:
            last = str(error)
        else:
            sdists = [f for f in files if f["packagetype"] == "sdist"]
            if sdists and sdists[0]["digests"]["sha256"] == sha256:
                return sdists[0]["url"]
            last = "PyPI serves a different sdist than the one built"
        if attempt + 1 < attempts:
            time.sleep(delay)
    raise SystemExit(f"cannot find the PyPI sdist for {version}: {last}")


def render_formula(root: Path, sdist: Path, url: str | None = None, from_pypi: bool = False) -> str:
    """Return the formula with the sdist's checksum; url defaults to the PyPI one in the template."""
    version = read_project_version(root)
    if sdist.name != f"agentleash_cli-{version}.tar.gz":
        raise SystemExit(f"{sdist.name} is not the sdist for {version}")
    digest = hashlib.sha256(sdist.read_bytes()).hexdigest()
    if from_pypi:
        url = pypi_sdist_url(version, digest)
    text = (root / FORMULA).read_text(encoding="utf-8")
    for pattern in (FORMULA_URL, FORMULA_SHA):
        if len(pattern.findall(text)) != 1:
            raise SystemExit(f"{FORMULA}: expected exactly one match for {pattern.pattern}")
    # Callables, so a backslash or group reference in the url is never read as a template.
    text = FORMULA_SHA.sub(lambda _: digest, text)
    return FORMULA_URL.sub(lambda _: url, text) if url else text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    check_cmd = sub.add_parser("check", help="exit 1 if any file differs from pyproject.toml")
    check_cmd.add_argument("--tag", help="release tag that must equal v<version>")
    version_cmd = sub.add_parser("version", help="print the pyproject.toml version")
    version_cmd.add_argument("--semver", action="store_true", help="print the semver form (1.2.0-rc.1)")
    sub.add_parser("bundle-npm", help="copy the Python source into packaging/npm for publishing")
    formula_cmd = sub.add_parser("formula", help="print the Homebrew formula for a built sdist")
    formula_cmd.add_argument("--sdist", required=True, type=Path, help="the agentleash_cli-<version>.tar.gz to checksum")
    source = formula_cmd.add_mutually_exclusive_group()
    source.add_argument("--url", help="download URL to write instead of the template's (for local tests)")
    source.add_argument("--from-pypi", action="store_true", help="use the URL PyPI serves, after checking it is this sdist")
    sub.add_parser("stamp", help="write the pyproject.toml version into every file")
    args = parser.parse_args(argv)

    if args.command == "version":
        version = read_project_version()
        print(to_semver(version) if args.semver else version)
        return 0

    if args.command == "bundle-npm":
        print(f"bundled into {bundle_npm(ROOT).relative_to(ROOT)}")
        return 0

    if args.command == "formula":
        print(render_formula(ROOT, args.sdist, args.url, args.from_pypi), end="")
        return 0

    if args.command == "stamp":
        changed = stamp(ROOT)
        print("stamped: " + ", ".join(changed) if changed else "already in sync")
        return 0

    problems = check(ROOT, args.tag)
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        if any("expected" in p for p in problems):
            print("run: python3 tools/release.py stamp", file=sys.stderr)
        return 1
    print(f"all versions match {read_project_version()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
