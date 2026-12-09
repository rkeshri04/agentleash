"""Load .agentleash.json and the AGENTLEASH_ALLOW escape hatch."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_FILE = ".agentleash.json"
ALLOW_VARIABLE = "AGENTLEASH_ALLOW"
RULES = ("budget", "deleted", "deps")
BLOCK, WARN, OFF = LEVELS = ("block", "warn", "off")


class ConfigError(Exception):
    """The configuration is unusable. The CLI maps this to exit code 2."""


@dataclass(frozen=True, slots=True)
class Config:
    rules: dict[str, str] = field(default_factory=lambda: dict.fromkeys(RULES, BLOCK))
    max_lines: int = 500
    max_new_files: int = 10
    budget_ignore: tuple[str, ...] = ()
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
    for key in ("budget_ignore", "ignore_deps"):
        if key not in data:
            continue
        names = data[key]
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ConfigError(f"{key} in {CONFIG_FILE} must be a list of strings")
        data[key] = tuple(names)
    if "rules" in data:
        data["rules"] = _rule_levels(data["rules"])
    return Config(**data)


def _rule_levels(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError(f"rules in {CONFIG_FILE} must be an object")
    for rule, level in value.items():
        if rule not in RULES:
            raise ConfigError(
                f"unknown rule in {CONFIG_FILE}: {rule} (expected {', '.join(RULES)})"
            )
        if level not in LEVELS:
            raise ConfigError(
                f"rules.{rule} in {CONFIG_FILE} must be one of: {', '.join(LEVELS)}"
            )
    return {**Config().rules, **value}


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
