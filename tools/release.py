#!/usr/bin/env python3
"""Keep every packaged version in step with pyproject.toml.

  python3 tools/release.py check [--tag v1.2.3]   fail if any file drifts
  python3 tools/release.py stamp                  rewrite every file to match
  python3 tools/release.py version [--semver]     print the pyproject.toml version
  python3 tools/release.py bundle-npm             copy the Python source into packaging/npm
  python3 tools/release.py formula --sdist FILE   print the Homebrew formula for a built sdist
  python3 tools/release.py pyz --out DIR          build the zipapp and the Windows zip
  python3 tools/release.py scoop --zip FILE       print the Scoop manifest for the Windows zip
  python3 tools/release.py winget --zip FILE --out DIR   write the winget manifests for the Windows zip
  python3 tools/release.py pkgbuild --sdist FILE  print the AUR PKGBUILD for a built sdist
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
import zipfile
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
    Target("packaging/scoop/agentleash-cli.json", re.compile(r'(?<=^  "version": ")[^"]+(?=")', re.M)),
    Target("packaging/homebrew/agentleash-cli.rb", re.compile(r"(?<=agentleash_cli-)[^\"/]+?(?=\.tar\.gz)")),
    Target("packaging/aur/PKGBUILD", re.compile(r"(?<=^pkgver=)\S+", re.M)),
    *(
        Target(f"packaging/winget/rkeshri04.agentleash-cli{suffix}.yaml", re.compile(r"(?<=^PackageVersion: )\S+", re.M))
        for suffix in ("", ".installer", ".locale.en-US")
    ),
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


RELEASE_DOWNLOAD = "https://github.com/rkeshri04/agentleash/releases/download"
PYPI_SOURCE = "https://files.pythonhosted.org/packages/source/a/agentleash-cli/agentleash_cli-$pkgver.tar.gz"
# Zip timestamps cannot predate 1980; a fixed one keeps builds byte-identical.
ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)
PYZ_SHEBANG = b"#!/usr/bin/env python3\n"
# Written as the archive's __main__.py: zipapp's own entry point would drop main()'s exit code.
PYZ_MAIN = """\
import sys

if sys.version_info < (3, 10):
    sys.stderr.write("agentleash: Python 3.10 or newer is required (this is %d.%d)\\n" % sys.version_info[:2])
    sys.exit(2)

from agentleash.cli import main

sys.exit(main())
"""


def pyz_name(version: str) -> str:
    return f"agentleash-{version}.pyz"


def windows_zip_name(version: str) -> str:
    return f"agentleash-{version}-windows.zip"


def release_url(version: str, filename: str) -> str:
    return f"{RELEASE_DOWNLOAD}/v{version}/{filename}"


def write_zip(target, entries: dict[str, bytes]) -> None:
    """Write entries to a file object in sorted order with fixed metadata."""
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(entries.items()):
            info = zipfile.ZipInfo(name, ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            # Windows would otherwise record system 0 and change the bytes.
            info.create_system = 3
            info.external_attr = 0o644 << 16
            archive.writestr(info, data, compresslevel=9)


def build_pyz(root: Path, out: Path) -> Path:
    """Write the single-file zipapp, runnable as `python agentleash-X.pyz` or directly on POSIX."""
    source = root / "src" / "agentleash"
    entries = {"__main__.py": PYZ_MAIN.encode()}
    for path in source.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
            entries[f"agentleash/{path.relative_to(source).as_posix()}"] = path.read_bytes()
    out.mkdir(parents=True, exist_ok=True)
    target = out / pyz_name(read_project_version(root))
    with target.open("wb") as handle:
        handle.write(PYZ_SHEBANG)
        write_zip(handle, entries)
    target.chmod(0o755)
    return target


def build_windows_zip(root: Path, pyz: Path, out: Path) -> Path:
    """Zip the zipapp with a launcher that finds Python, for Scoop and winget."""
    launcher = (root / "packaging" / "windows" / "agentleash.cmd").read_text(encoding="utf-8")
    entries = {
        "agentleash.pyz": pyz.read_bytes(),
        # cmd.exe mishandles labels in a batch file with bare LF line endings.
        "agentleash.cmd": launcher.replace("\r\n", "\n").replace("\n", "\r\n").encode(),
    }
    target = out / windows_zip_name(read_project_version(root))
    with target.open("wb") as handle:
        write_zip(handle, entries)
    return target


def checked_artifact(path: Path, expected_name: str) -> str:
    """Return the file's sha256, refusing a file built for another version."""
    if path.name != expected_name:
        raise SystemExit(f"{path.name} is not {expected_name}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fill(text: str, source: str, **tokens: str) -> str:
    """Replace each @NAME@ placeholder exactly once and fail if any is left over."""
    for name, value in tokens.items():
        marker = f"@{name}@"
        if text.count(marker) != 1:
            raise SystemExit(f"{source}: expected exactly one {marker}")
        # Not str.format or re.sub: values such as URLs may hold braces or backslashes.
        text = text.replace(marker, value)
    left = re.findall(r"@[A-Z0-9_]+@", text)
    if left:
        raise SystemExit(f"{source}: unfilled placeholder {left[0]}")
    return text


def render_scoop(root: Path, archive: Path, url: str | None = None) -> str:
    version = read_project_version(root)
    digest = checked_artifact(archive, windows_zip_name(version))
    path = "packaging/scoop/agentleash-cli.json"
    text = (root / path).read_text(encoding="utf-8")
    return fill(text, path, URL=url or release_url(version, archive.name), SHA256=digest)


def render_winget(root: Path, archive: Path, url: str | None = None) -> dict[str, str]:
    """Return the three manifest files keyed by file name."""
    version = read_project_version(root)
    digest = checked_artifact(archive, windows_zip_name(version))
    files = {}
    for path in sorted((root / "packaging" / "winget").glob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        if path.name.endswith(".installer.yaml"):
            text = fill(text, path.name, URL=url or release_url(version, archive.name), SHA256=digest.upper())
        files[path.name] = text
    return files


def render_pkgbuild(root: Path, sdist: Path, url: str | None = None) -> str:
    version = read_project_version(root)
    digest = checked_artifact(sdist, f"agentleash_cli-{version}.tar.gz")
    path = "packaging/aur/PKGBUILD"
    text = (root / path).read_text(encoding="utf-8")
    return fill(text, path, SOURCE=url or PYPI_SOURCE, SHA256=digest)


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
    pyz_cmd = sub.add_parser("pyz", help="build the zipapp and the Windows zip")
    pyz_cmd.add_argument("--out", required=True, type=Path, help="directory to write them to")
    for name, noun in (("scoop", "the Scoop manifest"), ("winget", "the winget manifests")):
        cmd = sub.add_parser(name, help=f"render {noun} for the Windows zip")
        cmd.add_argument("--zip", required=True, type=Path, help="the agentleash-<version>-windows.zip to checksum")
        cmd.add_argument("--url", help="download URL to write instead of the GitHub Release one (for local tests)")
        if name == "winget":
            cmd.add_argument("--out", required=True, type=Path, help="directory to write the three files to")
    pkgbuild_cmd = sub.add_parser("pkgbuild", help="print the AUR PKGBUILD for a built sdist")
    pkgbuild_cmd.add_argument("--sdist", required=True, type=Path, help="the agentleash_cli-<version>.tar.gz to checksum")
    pkgbuild_cmd.add_argument("--url", help="makepkg source to write instead of the PyPI one (for local tests)")
    sub.add_parser("stamp", help="write the pyproject.toml version into every file")
    args = parser.parse_args(argv)

    if args.command == "version":
        version = read_project_version()
        print(to_semver(version) if args.semver else version)
        return 0

    if args.command == "pyz":
        pyz = build_pyz(ROOT, args.out)
        print(pyz)
        print(build_windows_zip(ROOT, pyz, args.out))
        return 0

    if args.command == "scoop":
        print(render_scoop(ROOT, args.zip, args.url), end="")
        return 0

    if args.command == "winget":
        args.out.mkdir(parents=True, exist_ok=True)
        for name, text in render_winget(ROOT, args.zip, args.url).items():
            (args.out / name).write_text(text, encoding="utf-8", newline="\n")
            print(args.out / name)
        return 0

    if args.command == "pkgbuild":
        print(render_pkgbuild(ROOT, args.sdist, args.url), end="")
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
