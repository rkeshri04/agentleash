"""Print shell completion scripts for the agentleash command."""

from __future__ import annotations

SHELLS = ("bash", "zsh", "fish")

# Kept by hand: tests compare it with the argument parser, so it cannot drift.
# Descriptions must not contain single quotes, since fish and zsh quote with them.
COMMANDS: dict[str, tuple[str, dict[str, str]]] = {
    "check": (
        "check the current changes",
        {
            "--staged": "check the index (default)",
            "--unstaged": "check unstaged edits to tracked files",
            "--base": "check the commits since HEAD forked from a branch",
            "--json": "print the result as JSON",
        },
    ),
    "init": ("set up agentleash in this repository", {}),
    "demo": ("print a sample violation report", {}),
    "doctor": ("check that agentleash is installed and wired into commits", {}),
    "completions": ("print a shell completion script", {}),
}
GLOBAL_FLAGS = {"--version": "show the version", "--help": "show help"}

_BRANCHES = "git for-each-ref --format='%(refname:short)' refs/heads refs/remotes 2>/dev/null"


def render(shell: str) -> str:
    """Return the completion script for bash, zsh or fish."""
    return {"bash": _bash, "zsh": _zsh, "fish": _fish}[shell]()


def _bash() -> str:
    arms = []
    for name, (_, flags) in COMMANDS.items():
        words = " ".join([*(["bash zsh fish"] if name == "completions" else flags), "--help"])
        arms.append(f'        {name}) COMPREPLY=($(compgen -W "{words}" -- "$cur")) ;;')
    commands = " ".join([*COMMANDS, *GLOBAL_FLAGS])
    return f"""\
# bash completion for agentleash: source this file, or save it in bash-completion's directory.
_agentleash() {{
    local cur prev
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    COMPREPLY=()
    if [[ $COMP_CWORD -eq 1 ]]; then
        COMPREPLY=($(compgen -W "{commands}" -- "$cur"))
        return
    fi
    if [[ $prev == --base ]]; then
        COMPREPLY=($(compgen -W "$({_BRANCHES})" -- "$cur"))
        return
    fi
    case "${{COMP_WORDS[1]}}" in
{chr(10).join(arms)}
    esac
}}
complete -F _agentleash agentleash
"""


def _zsh() -> str:
    commands = "\n".join(f"    '{name}:{help_}'" for name, (help_, _) in COMMANDS.items())
    arms = []
    for name, (_, flags) in COMMANDS.items():
        if name == "completions":
            arms.append(f"        {name}) _values 'shell' {' '.join(SHELLS)} ;;")
            continue
        specs = " \\\n            ".join(
            f"'{flag}[{help_}]" + (":branch:_agentleash_branches'" if flag == "--base" else "'")
            for flag, help_ in flags.items()
        )
        arms.append(f"        {name}) _arguments {specs or '-'} ;;")
    return f"""\
#compdef agentleash
# zsh completion for agentleash: save as _agentleash in a directory on your fpath.
_agentleash_branches() {{
  local -a branches
  branches=(${{(f)"$({_BRANCHES})"}})
  compadd -a branches
}}

_agentleash() {{
  local -a commands
  commands=(
{commands}
  )
  _arguments -C \\
    '--version[{GLOBAL_FLAGS["--version"]}]' \\
    '(-h --help)'{{-h,--help}}'[{GLOBAL_FLAGS["--help"]}]' \\
    '1: :->command' \\
    '*:: :->args'
  case $state in
    command) _describe 'command' commands ;;
    args)
      case $words[1] in
{chr(10).join(arms)}
      esac
      ;;
  esac
}}

if [ "$funcstack[1]" = "_agentleash" ]; then
  _agentleash "$@"
else
  compdef _agentleash agentleash
fi
"""


def _fish() -> str:
    lines = ["# fish completion for agentleash: save as ~/.config/fish/completions/agentleash.fish"]
    lines.append("complete -c agentleash -f")
    first = "__fish_use_subcommand"
    for flag, help_ in GLOBAL_FLAGS.items():
        lines.append(f"complete -c agentleash -n {first} -l {flag[2:]} -d '{help_}'")
    for name, (help_, flags) in COMMANDS.items():
        lines.append(f"complete -c agentleash -n {first} -a {name} -d '{help_}'")
        condition = f"'__fish_seen_subcommand_from {name}'"
        for flag, flag_help in flags.items():
            extra = f" -x -a '({_BRANCHES})'" if flag == "--base" else ""
            lines.append(f"complete -c agentleash -n {condition} -l {flag[2:]}{extra} -d '{flag_help}'")
        if name == "completions":
            lines.append(f"complete -c agentleash -n {condition} -a '{' '.join(SHELLS)}'")
    return "\n".join(lines) + "\n"
