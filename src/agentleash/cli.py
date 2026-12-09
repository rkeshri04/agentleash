"""Parse the command line, run the guardrails and choose the exit code."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from agentleash import __version__
from agentleash.config import ConfigError
from agentleash.formatter import (
    format_error,
    format_history,
    format_init_header,
    format_init_hint,
    format_report,
    format_step,
    use_color,
)
from agentleash.git import GitError
from agentleash.rules import check_repository

EXIT_PASS = 0
EXIT_VIOLATION = 1
EXIT_ERROR = 2  # Also what argparse uses for bad usage.


def main(argv: Sequence[str] | None = None) -> int:
    """Run agentleash and return its exit code."""
    # Diffs can hold characters the terminal cannot encode. Crashing on one
    # would exit 1, which callers read as a violation.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    args = _build_parser().parse_args(argv)
    return args.run(args)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentleash",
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

    init = commands.add_parser(
        "init",
        help="set up agentleash in this repository",
        description="Write .agentleash.json and install the git pre-commit and "
        "Claude Code hooks. Safe to run again.",
        allow_abbrev=False,
    )
    init.set_defaults(run=_init)

    demo = commands.add_parser(
        "demo",
        help="print a sample violation report",
        description="Print a sample report. Reads and changes nothing.",
        allow_abbrev=False,
    )
    demo.set_defaults(run=_demo)

    # Without help text it is left out of --help: only Claude Code calls it.
    hook = commands.add_parser("hook", allow_abbrev=False)
    hook.add_argument("event", choices=("stop", "pre-bash", "pre-edit"))
    hook.set_defaults(run=_hook)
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
        report, files = check_repository(mode, base=args.base)
    except (GitError, ConfigError) as error:
        print(format_error(str(error), color=use_color(sys.stderr)), file=sys.stderr)
        return EXIT_ERROR

    print(format_report(report, files, source, color=use_color(sys.stdout)))
    return EXIT_VIOLATION if report.violations else EXIT_PASS


def _init(args: argparse.Namespace) -> int:
    import shutil

    from agentleash.config import load_config
    from agentleash.history import commit_sizes
    from agentleash.install import FAILED, init_repository

    try:
        result = init_repository()
    except GitError as error:
        print(format_error(str(error), color=use_color(sys.stderr)), file=sys.stderr)
        return EXIT_ERROR

    shown = use_color(sys.stdout)
    print(format_init_header(result.root, result.stacks, color=shown))
    failed = False
    for step in result.steps:
        if step.status == FAILED:
            failed = True
            message = f"{step.path}: {step.detail}"
            color = use_color(sys.stderr)
            print(format_error(message, color=color), file=sys.stderr)
        else:
            print(format_step(step.status, step.path, step.detail, color=shown))
    if not failed:
        config = load_config(result.root)
        sizes = commit_sizes(result.root, config.budget_ignore)
        # A handful of commits, as in a new or shallow clone, says little.
        if len(sizes) >= 10:
            print()
            print(format_history(sizes, config.max_lines))
        print()
        print(format_init_hint(color=shown))

    if shutil.which("agentleash") is None:
        print(
            "warning: `agentleash` is not on PATH, and the installed hooks call it "
            "by name",
            file=sys.stderr,
        )
    return EXIT_ERROR if failed else EXIT_PASS


def _hook(args: argparse.Namespace) -> int:
    # These exit codes follow the Claude Code hook protocol, not check's.
    from agentleash import claude_hooks

    handlers = {
        "stop": claude_hooks.stop,
        "pre-bash": claude_hooks.pre_bash,
        "pre-edit": claude_hooks.pre_edit,
    }
    return handlers[args.event]()


def _demo(args: argparse.Namespace) -> int:
    # Imported here so that check does not pay for the sample data.
    from agentleash.demo import demo_diff, demo_report

    print("Sample data: your repository is not read or changed.\n")
    color = use_color(sys.stdout)
    print(format_report(demo_report(), demo_diff(), "staged changes", color=color))
    return EXIT_PASS
