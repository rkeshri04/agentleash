"""Answer the Claude Code Stop and PreToolUse hooks."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator

from diffguard.config import ConfigError
from diffguard.diff_parser import GitError, run_git
from diffguard.formatter import format_error, format_report
from diffguard.rules import check_repository

STOP_COMMAND = "diffguard hook stop"
PRE_BASH_COMMAND = "diffguard hook pre-bash"

_ALLOW = 0
_FAILED = 1
_BLOCK = 2

_HEREDOC = re.compile(
    r"""((?<!<)<<(?!<)-?[ \t]*(['"]?)(\w+)\2[^\n]*\n)(?:.*?\n)??[ \t]*\3[ \t]*(?=\n|$)""",
    re.DOTALL,
)
_TOKEN = re.compile(
    r"""
    (?P<blank>[ \t\r]+)
    |(?P<comment>\#[^\n]*)
    |(?P<operator>[;&|()<>\n]+)
    |(?P<word>(?:'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^ \t\r\n;&|()<>'"\\])+)
    """,
    re.VERBOSE | re.DOTALL,
)
_QUOTING = re.compile(r"""'([^']*)'|"((?:\\.|[^"\\])*)"|\\(.)""", re.DOTALL)

_PREFIXES = frozenset(
    "! { command do elif else env exec if nohup sudo then time until while".split()
)
_SHELLS = frozenset({"bash", "dash", "sh", "zsh"})
_GIT_OPTIONS_WITH_VALUE = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
)
_COMMIT_OPTIONS_WITH_VALUE = frozenset(
    "--author --cleanup --date --file --fixup --message --pathspec-from-file "
    "--reedit-message --reuse-message --squash --template --trailer".split()
)


def stop() -> int:
    """Keep Claude working while its changes break a guardrail."""
    payload = _read_payload()
    if payload is None:
        return _FAILED

    try:
        directory = _repository_directory()
        source = "staged changes"
        report, files = check_repository("staged", cwd=directory)
        if not files:
            source = "unstaged changes"
            report, files = check_repository("unstaged", cwd=directory)
    except (GitError, ConfigError) as error:
        # Blocking would trap Claude on a problem that is not in its diff.
        print(format_error(str(error)), file=sys.stderr)
        return _FAILED

    text = format_report(report, files, source)
    if report.violations:
        # Set once a Stop hook has already sent Claude back. Blocking again would
        # loop when the right answer is to stop and ask the user for approval.
        if not payload.get("stop_hook_active"):
            print(text, file=sys.stderr)
            return _BLOCK
        _tell_user(f"diffguard: still failing, not blocking again.\n{text}")
    elif report.bypassed:
        _tell_user(text)
    return _ALLOW


def pre_bash() -> int:
    """Refuse a Bash command that would commit without running git hooks."""
    payload = _read_payload()
    if payload is None:
        return _FAILED

    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    flag = find_hook_bypass(command) if isinstance(command, str) else None
    if flag is None:
        return _ALLOW

    print(
        f"diffguard: blocked `git commit {flag}` because it skips the pre-commit "
        "check. Commit without that flag. If the check fails, fix the violations "
        "or ask the user.",
        file=sys.stderr,
    )
    return _BLOCK


def find_hook_bypass(command: str) -> str | None:
    """Return the flag that makes a git commit in a shell command skip hooks."""
    for words in _simple_commands(command):
        flag = _bypass_in(words)
        if flag:
            return flag
    return None


def _read_payload() -> dict | None:
    # A person running the hook by hand has no payload to give.
    if sys.stdin.isatty():
        return {}
    try:
        payload = json.loads(sys.stdin.buffer.read() or b"{}")
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        print(format_error("hook input is not a JSON object"), file=sys.stderr)
        return None
    return payload


def _repository_directory() -> str | None:
    # Hooks run wherever Claude last changed directory, which may be outside the
    # repository. The check must not be skippable that way.
    probe = run_git(["git", "rev-parse", "--is-inside-work-tree"], None)
    if probe.stdout.strip() == b"true":
        return None
    return os.environ.get("CLAUDE_PROJECT_DIR")


def _tell_user(message: str) -> None:
    print(json.dumps({"systemMessage": message}))


def _simple_commands(command: str) -> Iterator[list[str]]:
    """Split shell text into the words of each command, without redirections."""
    # Heredoc bodies are data: a commit message may quote anything, including -n.
    text = _HEREDOC.sub(r"\1", command).replace("\\\n", "")
    words: list[str] = []
    redirected = False
    position = 0
    while match := _TOKEN.match(text, position):
        position = match.end()
        token = match[0]
        if match.lastgroup == "word":
            if not redirected:
                words.append(_QUOTING.sub(_unquoted, token))
            redirected = False
        elif match.lastgroup == "operator":
            if set(token) & set("<>") and not set(token) & set(";|()\n"):
                redirected = True
            else:
                yield words
                words = []
    yield words


def _unquoted(match: re.Match[str]) -> str:
    single, double, escaped = match.groups()
    if double is not None:
        return re.sub(r'\\(["\\$`])', r"\1", double)
    return single if single is not None else escaped


def _bypass_in(words: list[str]) -> str | None:
    start = 0
    while start < len(words) and (
        words[start] in _PREFIXES
        or words[start].startswith("-")
        or re.match(r"\w+=", words[start])
    ):
        start += 1
    if start == len(words):
        return None
    program, args = os.path.basename(words[start]), words[start + 1 :]

    if program in _SHELLS:
        for option, script in zip(args, args[1:]):
            if re.fullmatch(r"-[a-z]*c[a-z]*", option):
                return find_hook_bypass(script)
    if program != "git":
        return None

    remaining = iter(args)
    for arg in remaining:
        if arg in _GIT_OPTIONS_WITH_VALUE:
            next(remaining, None)
        elif not arg.startswith("-"):
            return _commit_bypass(remaining) if arg == "commit" else None
    return None


def _commit_bypass(args: Iterator[str]) -> str | None:
    for arg in args:
        if arg == "--":
            break
        if arg.startswith("--"):
            if arg.startswith("--no-veri") and "--no-verify".startswith(arg):
                return arg
            if arg in _COMMIT_OPTIONS_WITH_VALUE:
                next(args, None)
        elif arg.startswith("-"):
            for position, letter in enumerate(arg[1:], start=1):
                if letter == "n":
                    return "-n"
                if letter in "mFCct":  # The rest, or the next word, is its value.
                    if position == len(arg) - 1:
                        next(args, None)
                    break
                if letter in "uS":  # Takes an optional attached value.
                    break
    return None
