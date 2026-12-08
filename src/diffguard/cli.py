"""Parse the command line, run the guardrails and choose the exit code."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from diffguard import __version__
from diffguard.config import ALLOW_VARIABLE, ConfigError, load_config, parse_allow
from diffguard.diff_parser import GitError, get_diff
from diffguard.formatter import format_error, format_report, use_color
from diffguard.rules import run_rules
from diffguard.snapshot import open_snapshot

EXIT_PASS = 0
EXIT_VIOLATION = 1
EXIT_ERROR = 2  # Also what argparse uses for bad usage.


def main(argv: Sequence[str] | None = None) -> int:
    """Run diffguard and return its exit code."""
    # Diffs can hold characters the terminal cannot encode. Crashing on one
    # would exit 1, which callers read as a violation.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    args = _build_parser().parse_args(argv)
    return args.run(args)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diffguard",
        description="Check a git diff for bloat, silent deletions and unused "
        "dependencies.",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    commands = parser.add_subparsers(metavar="command", required=True)

    check = commands.add_parser(
        "check",
        help="check the current changes",
        description="Check a diff. Exit codes: 0 pass, 1 violation, "
        "2 git or config error.",
        allow_abbrev=False,
    )
    source = check.add_mutually_exclusive_group()
    source.add_argument(
        "--staged", action="store_true", help="check the index (default)"
    )
    source.add_argument(
        "--unstaged",
        action="store_true",
        help="check unstaged edits to tracked files",
    )
    source.add_argument(
        "--base",
        metavar="BRANCH",
        type=_branch,
        help="check the commits since HEAD forked from BRANCH",
    )
    check.set_defaults(run=_check)

    demo = commands.add_parser(
        "demo",
        help="print a sample violation report",
        description="Print a sample report. Reads and changes nothing.",
        allow_abbrev=False,
    )
    demo.set_defaults(run=_demo)
    return parser


def _branch(value: str) -> str:
    if not value:
        raise argparse.ArgumentTypeError("branch name must not be empty")
    return value


def _check(args: argparse.Namespace) -> int:
    if args.base:
        mode, source = "base", f"changes since {args.base}"
    else:
        mode = "unstaged" if args.unstaged else "staged"
        source = f"{mode} changes"

    try:
        snapshot = open_snapshot(mode)
        config = load_config(snapshot.root)
        allowed = parse_allow(os.environ.get(ALLOW_VARIABLE))
        files = get_diff(mode, base=args.base)
        report = run_rules(files, snapshot, config, allowed)
    except (GitError, ConfigError) as error:
        print(format_error(str(error), color=use_color(sys.stderr)), file=sys.stderr)
        return EXIT_ERROR

    print(format_report(report, files, source, color=use_color(sys.stdout)))
    return EXIT_VIOLATION if report.violations else EXIT_PASS


def _demo(args: argparse.Namespace) -> int:
    # Imported here so that check does not pay for the sample data.
    from diffguard.demo import demo_diff, demo_report

    print("Sample data: your repository is not read or changed.\n")
    color = use_color(sys.stdout)
    print(format_report(demo_report(), demo_diff(), "staged changes", color=color))
    return EXIT_PASS
