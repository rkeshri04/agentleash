"""Load .diffguard.json and the DIFFGUARD_ALLOW escape hatch."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

CONFIG_FILE = ".diffguard.json"
ALLOW_VARIABLE = "DIFFGUARD_ALLOW"
RULES = ("budget", "deleted", "deps")


class ConfigError(Exception):
    """The configuration is unusable. The CLI maps this to exit code 2."""


@dataclass(frozen=True, slots=True)
class Config:
    max_lines: int = 250
    max_new_files: int = 5
    ignore_deps: tuple[str, ...] = ()


def load_config(root: str | os.PathLike[str]) -> Config:
    """Read the config file at the repository root, falling back to defaults."""
    try:
        text = (Path(root) / CONFIG_FILE).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return Config()
    except (OSError, UnicodeDecodeError) as error:
        raise ConfigError(f"cannot read {CONFIG_FILE}: {error}") from error

    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ConfigError(f"{CONFIG_FILE} is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise ConfigError(f"{CONFIG_FILE} must contain a JSON object")

    # A misspelled key would otherwise leave the default in force unnoticed.
    unknown = sorted(data.keys() - set(Config.__dataclass_fields__))
    if unknown:
        raise ConfigError(f"unknown key in {CONFIG_FILE}: {', '.join(unknown)}")

    for key in ("max_lines", "max_new_files"):
        if key in data and (type(data[key]) is not int or data[key] < 0):
            raise ConfigError(f"{key} in {CONFIG_FILE} must be a non-negative integer")
    if "ignore_deps" in data:
        names = data["ignore_deps"]
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ConfigError(f"ignore_deps in {CONFIG_FILE} must be a list of strings")
        data["ignore_deps"] = tuple(names)
    return Config(**data)


def parse_allow(value: str | None) -> frozenset[str]:
    """Parse a comma-separated list of rules to bypass, or "all"."""
    names = {part.strip().lower() for part in (value or "").split(",")} - {""}
    unknown = sorted(names - {*RULES, "all"})
    if unknown:
        raise ConfigError(
            f"unknown rule in {ALLOW_VARIABLE}: {', '.join(unknown)} "
            f"(expected {', '.join(RULES)} or all)"
        )
    return frozenset(RULES) if "all" in names else frozenset(names)
