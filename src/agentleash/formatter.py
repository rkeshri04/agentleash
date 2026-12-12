"""Render check results as short, line-oriented text for people and AI agents."""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import TYPE_CHECKING, TextIO

from agentleash.config import ALLOW_VARIABLE, CONFIG_FILE, RULES
from agentleash.diff_parser import FileDiff
from agentleash.rules import Report, Violation

if TYPE_CHECKING:
    from agentleash.doctor import Check

JSON_VERSION = 1  # Bump when a key is removed or changes meaning; adding keys is not a change.

_BOLD = "1"
_DIM = "2"
_RED = "1;31"
_GREEN = "1;32"
_YELLOW = "1;33"


def use_color(stream: TextIO) -> bool:
    """Color only real terminals, and never when NO_COLOR is set."""
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    return stream.isatty()


def format_report(
    report: Report,
    files: Sequence[FileDiff],
    source: str,
    *,
    color: bool = False,
    for_agent: bool = False,
) -> str:
    """Render a report, where source names what was compared."""
    source = _printable(source)
    lines = []
    if report.bypassed:
        tag = _paint("[BYPASSED]", _YELLOW, color)
        names = ", ".join(report.bypassed)
        lines.append(f"{tag} {names}: not checked ({ALLOW_VARIABLE})")

    if report.violations:
        count = _count(len(report.violations), "problem")
        headline = _paint(f"agentleash: blocked, {count}", _RED, color)
        lines.append(f"{headline} in {source}")
        lines.append(format_findings(report, color=color))
        lines.append(_paint(_advice(report, for_agent), _DIM, color))
    elif len(report.bypassed) == len(RULES):
        lines.append("agentleash: every rule is bypassed, nothing was checked")
    elif nothing_checked(report):
        lines.append("agentleash: every rule is off or bypassed, nothing was checked")
    else:
        warned = len(report.warnings)
        extra = f" with {_count(warned, 'warning')}" if warned else ""
        passed = _paint(f"agentleash: passed{extra}", _YELLOW if warned else _GREEN, color)
        lines.append(f"{passed}, {_summary(files, source)}")
        if warned:
            lines.append(format_findings(report, color=color))
    return "\n".join(lines)


def nothing_checked(report: Report) -> bool:
    """Whether every rule is off or bypassed, so a pass would mean nothing."""
    return set(report.bypassed) | set(report.disabled) == set(RULES)


def format_json(report: Report, files: Sequence[FileDiff], source: str) -> str:
    """Render a report as one JSON object, for CI and other programs."""
    import json

    def finding(violation: Violation) -> dict[str, object]:
        return {
            "rule": violation.rule,
            "file": violation.file,
            "line": violation.line,
            "message": violation.message,
        }

    if report.violations:
        status = "blocked"
    elif nothing_checked(report):
        status = "unchecked"
    else:
        status = "passed"
    return json.dumps(
        {
            "version": JSON_VERSION,
            "status": status,
            "source": source,
            "files": len(files),
            "added": sum(len(f.added) for f in files),
            "removed": sum(len(f.removed) for f in files),
            "violations": [finding(v) for v in report.violations],
            "warnings": [finding(v) for v in report.warnings],
            "bypassed": list(report.bypassed),
            "disabled": list(report.disabled),
        },
        indent=2,
    )


def format_json_error(message: str) -> str:
    """Render a git or configuration failure as JSON."""
    import json

    return json.dumps({"version": JSON_VERSION, "status": "error", "error": message}, indent=2)


def format_findings(report: Report, *, color: bool = False) -> str:
    """Render one line for each problem, then one for each warning."""
    lines = [_violation(v, color) for v in report.violations]
    lines += [_violation(v, color, warning=True) for v in report.warnings]
    return "\n".join(lines)


def format_error(message: str, *, color: bool = False) -> str:
    """Render a git or configuration failure."""
    return f"{_paint('agentleash: error:', _RED, color)} {_printable(message)}"


def format_init_header(
    root: os.PathLike[str], stacks: Sequence[str], *, color: bool = False
) -> str:
    """Render the first line of an init report."""
    stack = ", ".join(stacks) if stacks else "no Python, JS or TS project files"
    title = _paint("agentleash init:", _BOLD, color)
    return f"{title} {_printable(os.fspath(root))} {_paint(f'({stack})', _DIM, color)}"


def format_step(
    status: str, path: str, detail: str = "", snippet: str = "", *, color: bool = False
) -> str:
    """Render what init did to one file, with any text the user must add by hand."""
    code = {"unchanged": _DIM, "manual": _YELLOW}.get(status, _GREEN)
    line = f"  {_paint(f'{status:<9}', code, color)} {_printable(path)}"
    if detail:
        line += f" {_paint(f'({_printable(detail)})', _DIM, color)}"
    if snippet:
        body = "\n".join(f"      {_printable(row)}" for row in snippet.splitlines())
        line += f"\n\n{body}\n"
    return line


def format_doctor(root: os.PathLike[str], checks: Sequence[Check], *, color: bool = False) -> str:
    """Render each doctor check on one line, with its fix underneath when it failed."""
    lines = []
    for check in checks:
        tag = _paint("[ok]", _GREEN, color) if check.ok else _paint("[problem]", _RED, color)
        lines.append(f"{tag} {check.name}: {_printable(check.detail)}")
        if check.fix:
            lines.append(f"    fix: {_printable(check.fix)}")
    problems = sum(not check.ok for check in checks)
    if problems:
        summary = _paint(f"agentleash doctor: {_count(problems, 'problem')} found", _RED, color)
    else:
        summary = _paint("agentleash doctor: healthy", _GREEN, color)
    return "\n".join([f"{_paint('agentleash doctor:', _BOLD, color)} {_printable(os.fspath(root))}", *lines, summary])


def format_history(sizes: Sequence[int], max_lines: int) -> str:
    """Render how often recent commits would have gone over the line limit."""
    over = sum(size > max_lines for size in sizes)
    typical = sorted(sizes)[(len(sizes) - 1) // 2]
    return (
        f"In your last {len(sizes)} commits, {over or 'none'} changed more than "
        f"{max_lines} lines.\nHalf changed {typical} or fewer."
    )


def format_init_hint(*, color: bool = False) -> str:
    """Render where to change what init set up."""
    settings = (
        ("rules", '"block" stops the commit, "warn" only tells you, "off" skips'),
        ("max_lines", "how many lines one commit may change"),
        ("max_new_files", "how many files one commit may add"),
    )
    lines = [_paint(f"To change what gets blocked, edit {CONFIG_FILE}:", _BOLD, color)]
    lines += [
        f"  {_paint(f'{name:<13}', _GREEN, color)}  {meaning}"
        for name, meaning in settings
    ]
    return "\n".join(lines)


def _violation(violation: Violation, color: bool, *, warning: bool = False) -> str:
    line = _paint(f"[{violation.rule}]", _YELLOW if warning else _RED, color)
    if warning:
        line += " (warning)"
    if violation.file is not None:
        location = _printable(violation.file)
        # Deleted lines are numbered in the old file, so "path:line" would point
        # a reader at unrelated code. The message quotes those numbers instead.
        if violation.line is not None and violation.rule != "deleted":
            location = f"{location}:{violation.line}"
        line += f" {_paint(location, _BOLD, color)}:"
    return f"{line} {_printable(violation.message)}"


def _advice(report: Report, for_agent: bool) -> str:
    # Keep rules that are already bypassed, so that copying the value works.
    failed = {v.rule for v in report.violations}
    allow = ",".join(r for r in RULES if r in failed or r in report.bypassed)
    quoted = [f'"{r}"' for r in RULES if r in failed]
    names = " and ".join(filter(None, [", ".join(quoted[:-1]), quoted[-1]]))
    it = "it" if len(report.violations) == 1 else "them"
    # An agent that is sent back is not committing yet, and only needs to know
    # not to allow anything on its own.
    if for_agent:
        return f"Fix {it}, or ask the user before allowing {it} ({ALLOW_VARIABLE}={allow})."
    return "\n".join(
        (
            f"Fix {it}, or if this is intended:",
            f"  this commit only:  {ALLOW_VARIABLE}={allow} git commit",
            f'  this project:      set {names} to "warn" or "off" under "rules" '
            f"in {CONFIG_FILE}",
            "Agents: ask the user before doing either.",
        )
    )


def _summary(files: Sequence[FileDiff], source: str) -> str:
    if not files:
        return f"no {source}"
    added = sum(len(f.added) for f in files)
    removed = sum(len(f.removed) for f in files)
    return f"{_count(len(files), 'file')} (+{added} -{removed}) in {source}"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _printable(text: str) -> str:
    # Paths and diff content are untrusted: a raw newline or escape sequence
    # could forge output lines or drive the terminal.
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def _paint(text: str, style: str, color: bool) -> str:
    return f"\033[{style}m{text}\033[0m" if color else text
