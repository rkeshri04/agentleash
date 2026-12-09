"""Answer the Claude Code Stop and PreToolUse hooks."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path

from agentleash.config import ALLOW_VARIABLE, CONFIG_FILE, ConfigError
from agentleash.diff_parser import FileDiff
from agentleash.formatter import format_error, format_findings, format_report
from agentleash.git import GitError, commit_runs_check, pre_commit_path
from agentleash.rules import Report, check_repository
from agentleash.snapshot import open_snapshot

STOP_COMMAND = "agentleash hook stop"
PRE_BASH_COMMAND = "agentleash hook pre-bash"
PRE_EDIT_COMMAND = "agentleash hook pre-edit"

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
_ASSIGNMENT = re.compile(r"(\w+)\+?=(.*)", re.DOTALL)
_ASSIGNING_BUILTINS = frozenset({"declare", "export", "local", "readonly", "typeset"})
_HOOKS_PATH = "core.hookspath"  # Git ignores the case of config keys.
_MOVES_HOOKS = "changes core.hooksPath, which can skip the pre-commit check"
# Path endings, besides the config file, that can switch the checks off.
_GUARDED_ENDINGS = (
    (".claude", "settings.json"),
    (".claude", "settings.local.json"),
    (".git", "config"),
    (".husky", "_", "pre-commit"),
)


def stop() -> int:
    """Keep Claude working while its changes break a guardrail."""
    payload = _read_payload()
    if payload is None:
        return _FAILED

    try:
        report, files, project = _check_uncommitted()
    except (GitError, ConfigError) as error:
        # Blocking would trap Claude on a problem that is not in its diff.
        print(format_error(str(error)), file=sys.stderr)
        return _FAILED

    text = format_report(report, files, "uncommitted changes", for_agent=True)
    notices = []
    if report.violations:
        # Set once a Stop hook has already sent Claude back. Blocking again would
        # loop when the right answer is to stop and ask the user for approval.
        if not payload.get("stop_hook_active"):
            print(text, file=sys.stderr)
            return _BLOCK
        # The full report was shown when Claude was sent back.
        findings = format_findings(report)
        notices.append(f"agentleash: still failing, not blocking again.\n{findings}")
    elif report.bypassed or report.warnings:
        notices.append(text)

    # Only for the user: Claude Code ignores this output when the hook blocks.
    if unchecked := _unchecked_commits(project):
        notices.append(unchecked)
    if notices:
        _tell_user("\n".join(notices))
    return _ALLOW


def pre_bash() -> int:
    """Block a commit that skips git hooks, and ask before other weakening."""
    payload = _read_payload()
    if payload is None:
        return _FAILED

    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return _ALLOW

    if flag := find_hook_bypass(command):
        print(
            f"agentleash: blocked `git commit {flag}` because it skips the pre-commit "
            "check. Commit without that flag. If the check fails, fix the violations "
            "or ask the user.",
            file=sys.stderr,
        )
        return _BLOCK
    if effect := find_guard_override(command):
        _ask_user(f"this command {effect}.")
    return _ALLOW


def pre_edit() -> int:
    """Ask the user before Claude edits a file that controls the checks."""
    payload = _read_payload()
    if payload is None:
        return _FAILED

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return _ALLOW
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if isinstance(path, str) and (name := _guarded_file(path, payload.get("cwd"))):
        _ask_user(f"Claude wants to change {name}, which controls the checks.")
    return _ALLOW


def find_hook_bypass(command: str) -> str | None:
    """Return the flag that makes a git commit in a shell command skip hooks."""
    for _, program, args in _invocations(command):
        if program == "git":
            _, subcommand, rest = _split_git(args)
            if subcommand == "commit" and (flag := _commit_bypass(iter(rest))):
                return flag
    return None


def find_guard_override(command: str) -> str | None:
    """Describe how a shell command would weaken the checks, if it would."""
    for assignments, program, args in _invocations(command):
        for name, value in assignments:
            if name == ALLOW_VARIABLE and value:
                return f"sets {ALLOW_VARIABLE}, which skips guardrail checks"
            if name.startswith("GIT_CONFIG_") and _HOOKS_PATH in value.lower():
                return _MOVES_HOOKS
        if program == "git":
            settings, subcommand, rest = _split_git(args)
            keys = {setting.partition("=")[0].lower() for setting in settings}
            if _HOOKS_PATH in keys or (
                subcommand == "config" and _writes_hooks_path(rest)
            ):
                return _MOVES_HOOKS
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


def _check_uncommitted() -> tuple[Report, list[FileDiff], str | None]:
    """Check the repository, and return the directory it was found from."""
    try:
        return (*check_repository("worktree"), None)
    except GitError:
        # Hooks run wherever Claude last changed directory, which may be outside
        # the repository. The check must not be skippable that way.
        project = os.environ.get("CLAUDE_PROJECT_DIR")
        if not project:
            raise
        return (*check_repository("worktree", cwd=project), project)


def _unchecked_commits(project: str | None) -> str | None:
    """Warn when a repository set up for agentleash no longer checks commits."""
    try:
        root = open_snapshot(cwd=project).root
        if not (root / CONFIG_FILE).is_file() or commit_runs_check(root):
            return None
    except (GitError, OSError):
        return None
    return (
        "agentleash: commits are not being checked, because the git pre-commit hook "
        "does not run agentleash. Run `agentleash init` to fix it."
    )


def _tell_user(message: str) -> None:
    print(json.dumps({"systemMessage": message}))


def _ask_user(reason: str) -> None:
    # "ask" puts this one tool call in front of the user. Nothing is remembered
    # here, so the next attempt asks again.
    decision = {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": f"agentleash: {reason} Approve only if intended.",
    }
    print(json.dumps({"hookSpecificOutput": decision}))


def _guarded_file(path: str, cwd: object) -> str | None:
    """Name the guarded file that a path points at, if any."""
    directory = cwd if isinstance(cwd, str) else os.getcwd()
    target = os.path.join(directory, path)
    # Both spellings, to cover a link to a guarded file and a guarded file that is
    # itself a link. Case is folded because macOS and Windows usually ignore it.
    spellings = {
        os.path.normpath(target).casefold(),
        os.path.realpath(target).casefold(),
    }
    for spelling in spellings:
        parts = Path(spelling).parts
        if parts[-1] == CONFIG_FILE:
            return CONFIG_FILE
        for ending in _GUARDED_ENDINGS:
            if parts[-len(ending) :] == ending:
                return "/".join(ending)

    # The hook can live anywhere core.hooksPath says, so ask git, but only for
    # a file with the right name.
    if not any(Path(spelling).name == "pre-commit" for spelling in spellings):
        return None
    for project in (os.environ.get("CLAUDE_PROJECT_DIR"), directory):
        if not project:
            continue
        try:
            hook = pre_commit_path(open_snapshot(cwd=project).root)
        except GitError:
            continue
        if os.path.realpath(hook).casefold() in spellings:
            return "the git pre-commit hook"
    return None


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


def _invocations(
    command: str,
) -> Iterator[tuple[list[tuple[str, str]], str, list[str]]]:
    """Yield the assignments, program and arguments of each command, nested too."""
    for words in _simple_commands(command):
        start = 0
        while start < len(words) and (
            words[start] in _PREFIXES
            or words[start].startswith("-")
            or _ASSIGNMENT.match(words[start])
        ):
            start += 1
        program = os.path.basename(words[start]) if start < len(words) else ""
        args = words[start + 1 :]

        candidates = words[:start]
        if program in _ASSIGNING_BUILTINS:
            candidates += args
        matches = filter(None, map(_ASSIGNMENT.match, candidates))
        yield [(match[1], match[2]) for match in matches], program, args

        if program in _SHELLS:
            for option, script in zip(args, args[1:]):
                if re.fullmatch(r"-[a-z]*c[a-z]*", option):
                    yield from _invocations(script)
                    break


def _split_git(args: list[str]) -> tuple[list[str], str, list[str]]:
    """Split git arguments into config overrides, subcommand and its arguments."""
    settings: list[str] = []
    remaining = iter(args)
    for arg in remaining:
        if arg in _GIT_OPTIONS_WITH_VALUE:
            value = next(remaining, "")
            if arg in ("-c", "--config-env"):
                settings.append(value)
        elif arg.startswith("--config-env="):
            settings.append(arg.partition("=")[2])
        elif not arg.startswith("-"):
            return settings, arg, list(remaining)
    return settings, "", []


def _writes_hooks_path(args: list[str]) -> bool:
    """Whether git config arguments set or remove core.hooksPath."""
    words = [arg.lower() for arg in args]
    if _HOOKS_PATH not in words or {"get", "--get", "--get-all"} & set(words):
        return False
    if {"unset", "--unset", "--unset-all"} & set(words):
        return True
    # Without a value after the key, git only prints it.
    after = words[words.index(_HOOKS_PATH) + 1 :]
    return any(not word.startswith("-") for word in after)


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
