"""Read dependency manifests and find where their packages are imported."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fnmatch import fnmatchcase

from agentleash.snapshot import Snapshot


class ManifestError(Exception):
    """A manifest could not be parsed."""


@dataclass(frozen=True, slots=True)
class Ecosystem:
    pathspecs: tuple[str, ...]
    # Packages that are run or auto-loaded, so no import is ever expected.
    tools: tuple[str, ...]
    unused: Callable[[Iterable[str], Snapshot], set[str]]


def normalize(name: str) -> str:
    """Fold case and treat runs of "-", "_" and "." as equal, as PyPI does."""
    return re.sub(r"[-_.]+", "-", name).lower()


def matches_any(name: str, patterns: Iterable[str]) -> bool:
    """Whether a package name matches any glob pattern, after normalizing both."""
    folded = normalize(name)
    return any(fnmatchcase(folded, normalize(pattern)) for pattern in patterns)


def ecosystem_for(path: str) -> Ecosystem | None:
    """Return the ecosystem of a manifest path, or None if it is not a manifest."""
    name = path.rpartition("/")[2]
    if name == "package.json":
        return NPM
    if name == "pyproject.toml" or fnmatchcase(name, "requirements*.txt"):
        return PYTHON
    return None


def declared_dependencies(path: str, text: str) -> set[str]:
    """Return the package names a manifest declares."""
    name = path.rpartition("/")[2]
    if name == "package.json":
        return _package_json(text)
    if name == "pyproject.toml":
        return _pyproject(text)
    return {found for line in text.split("\n") if (found := _requirement(line))}


def _package_json(text: str) -> set[str]:
    data = _load_json(text)
    names: set[str] = set()
    for section in ("dependencies", "devDependencies"):
        entries = data.get(section)
        if isinstance(entries, dict):
            names.update(entries)
    return names


def _load_json(text: str) -> dict:
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, RecursionError) as error:
        raise ManifestError(f"invalid JSON: {error}") from error
    if not isinstance(data, dict):
        raise ManifestError("expected a JSON object")
    return data


# The name must be followed by something a requirement allows, which rejects
# bare URLs and paths.
_REQUIREMENT = re.compile(
    r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?=$|[\[(<>=!~;@#\\])"
)


def _requirement(line: str) -> str | None:
    match = _REQUIREMENT.match(line)
    return match[1] if match else None


# pyproject.toml is scanned by hand because tomllib needs Python 3.11.
_TOML_MULTILINE = re.compile(r'"""(?:\\.|[^\\])*?"""|\'\'\'.*?\'\'\'', re.DOTALL)
_TOML_TOKEN = re.compile(r'"((?:\\.|[^"\\\n])*)"|\'([^\'\n]*)\'|#[^\n]*')
_TOML_KEY_PART = re.compile(r'"[^"]*"|\'[^\']*\'|[A-Za-z0-9_-]+')
_PART = f"(?:{_TOML_KEY_PART.pattern})"
_TOML_ASSIGNMENT = re.compile(rf"\s*({_PART}(?:\s*\.\s*{_PART})*)\s*=(.*)")


def _toml_key(text: str) -> tuple[str, ...]:
    return tuple(part.strip("\"'") for part in _TOML_KEY_PART.findall(text))


def _toml_entries(text: str) -> Iterable[tuple[tuple[str, ...], str]]:
    """Yield (full key path, raw value) for each assignment."""
    table: tuple[str, ...] = ()
    key: tuple[str, ...] = ()
    value: list[str] = []
    depth = 0
    for line in _TOML_MULTILINE.sub('""', text).split("\n"):
        if depth <= 0:
            if line.lstrip().startswith("["):
                table = _toml_key(line.partition("#")[0])
                continue
            match = _TOML_ASSIGNMENT.match(line)
            if not match:
                continue
            key, line = table + _toml_key(match[1]), match[2]
            value = []
        value.append(line)
        # Brackets inside strings and comments do not open or close arrays.
        code = _TOML_TOKEN.sub("", line)
        depth += code.count("[") + code.count("{") - code.count("]") - code.count("}")
        if depth <= 0:
            yield key, "\n".join(value)


def _toml_strings(value: str) -> list[str]:
    return [
        match[1] if match[1] is not None else match[2]
        for match in _TOML_TOKEN.finditer(value)
        if not match[0].startswith("#")
    ]


def _pyproject(text: str) -> set[str]:
    names: set[str] = set()
    for key, value in _toml_entries(text):
        if key == ("project", "dependencies") or (
            len(key) == 3 and key[:2] == ("project", "optional-dependencies")
        ) or (len(key) == 2 and key[0] == "dependency-groups"):
            # Inline tables such as {include-group = "x"} are not requirements.
            requirements = _toml_strings(re.sub(r"\{[^{}]*\}", "", value))
            names.update(filter(None, map(_requirement, requirements)))
        elif key[:2] == ("tool", "poetry"):
            rest = key[4:] if key[2:3] == ("group",) else key[2:]
            if len(rest) > 1 and rest[0] in ("dependencies", "dev-dependencies"):
                names.add(rest[1])
    names.discard("python")
    return names


# Distributions whose import name cannot be derived from the package name.
_IMPORT_ALIASES = {
    "attrs": ("attr",),
    "beautifulsoup4": ("bs4",),
    "djangorestframework": ("rest_framework",),
    "gitpython": ("git",),
    "grpcio": ("grpc",),
    "mysqlclient": ("mysqldb",),
    "opencv-python": ("cv2",),
    "opencv-python-headless": ("cv2",),
    "pillow": ("pil",),
    "protobuf": ("google_protobuf",),
    "pycryptodome": ("crypto",),
    "pyjwt": ("jwt",),
    "pymupdf": ("fitz",),
    "pyserial": ("serial",),
    "pyyaml": ("yaml",),
    "pyzmq": ("zmq",),
    "scikit-image": ("skimage",),
    "scikit-learn": ("sklearn",),
    "setuptools": ("setuptools", "pkg_resources"),
}

_PY_FROM = re.compile(r"(?:^|[:;])\s*from\s+([A-Za-z_][\w.]*)\s+import\b\s*\(?([^;]*)")
_PY_IMPORT = re.compile(r"(?:^|[:;])\s*import\s+([^;]+)")
_PY_DYNAMIC = re.compile(r"(?:import_module|__import__|importorskip)\(\s*['\"]([\w.]+)")


def _module_candidates(package: str) -> set[str]:
    name = normalize(package)
    candidates = {name, name.removeprefix("python-"), name.removesuffix("-python")}
    candidates.add(name.removesuffix("-binary"))
    candidates.update(_IMPORT_ALIASES.get(name, ()))
    return {candidate.replace("-", "_") for candidate in candidates}


def _imported_modules(line: str) -> Iterable[str]:
    code = line.partition("#")[0]
    if match := _PY_FROM.search(code):
        module = match[1]
        yield module
        # "from google.cloud import storage" uses google-cloud-storage.
        for item in match[2].split(","):
            if words := item.strip(" ()\\").split():
                yield f"{module}.{words[0]}"
    elif match := _PY_IMPORT.search(code):
        for item in match[1].split(","):
            if words := item.split():
                yield words[0]
    yield from _PY_DYNAMIC.findall(code)


def _unused_python(packages: Iterable[str], snapshot: Snapshot) -> set[str]:
    candidates = {package: _module_candidates(package) for package in packages}
    needles = {c.split("_")[0] or c for found in candidates.values() for c in found}
    imported: set[str] = set()
    for _, line in snapshot.grep(needles, PYTHON.pathspecs):
        for module in _imported_modules(line):
            parts = module.lower().split(".")
            imported.update("_".join(parts[:i]) for i in range(1, len(parts) + 1))
    return {package for package, found in candidates.items() if not found & imported}


def _unused_npm(packages: Iterable[str], snapshot: Snapshot) -> set[str]:
    packages = set(packages)
    # from "x", import "x", import("x"), require("x"), including subpaths.
    patterns = {
        package: re.compile(
            r"(?:\bfrom|\bimport|\brequire(?:\.resolve)?)\s*\(?\s*"
            rf"""(['"`])~?{re.escape(package)}(?:/[^'"`]*)?\1"""
        )
        for package in packages
    }
    used: set[str] = set()
    for path, line in snapshot.grep(packages, (*NPM.pathspecs, "*package.json")):
        if path.rpartition("/")[2] == "package.json":
            continue
        if not line.lstrip().startswith(("//", "/*", "*")):
            used.update(p for p, pattern in patterns.items() if pattern.search(line))
    return packages - used - _used_in_scripts(packages - used, snapshot)


def _used_in_scripts(packages: set[str], snapshot: Snapshot) -> set[str]:
    """Find packages whose command is run by a package.json script."""
    if not packages:
        return set()
    commands: list[str] = []
    paths = {path for path, _ in snapshot.grep(['"scripts"'], ("*package.json",))}
    for path in sorted(paths):
        try:
            scripts = _load_json(snapshot.read(path)).get("scripts")
        except ManifestError:
            continue
        if isinstance(scripts, dict):
            commands.extend(v for v in scripts.values() if isinstance(v, str))
    text = "\n".join(commands)
    return {
        package
        for package in packages
        if re.search(rf"(?<![\w@./-]){re.escape(package)}(?![\w./-])", text)
    }


_VENDORED = (
    ":(exclude,glob)**/node_modules/**",
    ":(exclude,glob)**/.venv/**",
    ":(exclude,glob)**/venv/**",
)

PYTHON = Ecosystem(
    pathspecs=("*.py", "*.pyi", *_VENDORED),
    tools=(
        "autopep8", "bandit", "black", "build", "bumpversion", "coverage",
        "flake8", "flake8-*", "gunicorn", "hatch", "hatchling", "hypercorn",
        "ipykernel", "isort", "jupyter", "jupyterlab", "mkdocs", "mkdocs-*",
        "mypy", "nox", "pip", "pip-tools", "poetry", "pre-commit", "pylint",
        "pyright", "pytest", "pytest-*", "ruff", "sphinx", "sphinx-*", "tox",
        "twine", "types-*", "*-stubs", "uv", "uvicorn", "wheel",
    ),
    unused=_unused_python,
)

NPM = Ecosystem(
    pathspecs=(
        "*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.cjs", "*.mts", "*.cts",
        "*.vue", "*.svelte", "*.astro", "*.css", "*.scss", *_VENDORED,
    ),
    tools=(
        "@types/*", "@babel/*", "@commitlint/*", "@eslint/*",
        "@typescript-eslint/*", "autoprefixer", "concurrently", "cross-env",
        "eslint", "eslint-*", "husky", "jest", "lint-staged", "nodemon",
        "npm-run-all", "postcss", "prettier", "prettier-plugin-*", "rimraf",
        "ts-node", "tsx", "typescript", "vite", "vitest", "webpack",
        "webpack-cli",
    ),
    unused=_unused_npm,
)
