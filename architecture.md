# Architecture

agentleash checks a git diff against fixed rules. It is deterministic, with no network access and no model calls, and uses only the Python standard library and `git`. For usage and configuration, see the [README](README.md).

## How a check runs

```
agentleash check            agentleash hook stop
      (cli)                  (claude_hooks)
        └──────────┬───────────────┘
                   ▼
        check_repository (rules)
           1. config       load .agentleash.json and AGENTLEASH_ALLOW
           2. diff_parser  run git diff, return changed lines per file
           3. rules        budget, deleted, deps
                   ▼
        formatter: one line per violation
```

- **Diff parser.** Turns `git diff -U0` into added and removed lines per file. Lockfiles, minified bundles and binaries are left out here, so no rule sees them.
- **Rules.** Each rule takes the parsed diff and returns violations. `budget` and `deleted` need nothing else. `deps` also reads manifests and searches the source for imports, through a snapshot that matches what was diffed: the index for staged changes, `HEAD` for a branch comparison, otherwise the working tree.
- **Guards.** Before Claude Code runs a command or edits a file, `claude_hooks` blocks commits that skip git hooks, and asks the user about actions that would weaken the checks. No diff is involved.
- **Output.** Each rule is set to `block`, `warn` or `off`. `check` exits `0` (pass, warnings included), `1` (a blocking problem) or `2` (git or config error). The Claude Code hooks use Claude Code's exit codes instead, where `2` means block.

## Source layout

All code is in `src/agentleash/`.

| Module | Responsibility |
| :--- | :--- |
| `cli.py` | Parse arguments, run the command, choose the exit code |
| `rules.py` | The three guardrails and `check_repository`, which runs them |
| `diff_parser.py` | Run `git diff` for each mode and parse the output |
| `snapshot.py` | Read and search files as they appear after the change |
| `manifests.py` | Parse `package.json`, `requirements*.txt` and `pyproject.toml`, and find imports |
| `config.py` | `.agentleash.json` and `AGENTLEASH_ALLOW` |
| `formatter.py` | Render reports and errors as text |
| `git.py` | Run git commands, and locate and inspect the pre-commit hook |
| `install.py` | `agentleash init`: write the config and install the hooks |
| `claude_hooks.py` | Respond when Claude Code calls a hook |
| `doctor.py` | `agentleash doctor`: check the install, config and hooks, and name the fix for each problem |
| `completions.py` | Shell completion scripts for `agentleash completions` |
| `history.py` | Count the lines in recent commits, so `init` can compare them with the limit |
| `demo.py` | Sample report for `agentleash demo`, produced by the real rules |
| `__main__.py` | Support `python -m agentleash` |

## Design principles

- **Heuristics, not parsers.** Rules match changed lines. This keeps checks fast and language support broad, at the cost of some false positives.
- **Checking is read-only.** Repository code is never executed, and your files and staged changes are never modified. To include untracked files, the Stop hook works on a temporary copy of the git index.
- **`init` does not destroy.** Existing hooks and settings are kept. A file that cannot be changed safely is left alone and reported.
- **Diff content is untrusted.** Control characters are escaped before printing, so a file cannot forge report lines or send terminal codes.
- **The user decides on exceptions.** Weakening the checks needs the user's approval, one action at a time. This catches direct attempts and is not a sandbox.
- **No silent gaps.** If a repository is set up but commits would not run the check, the Stop hook tells the user.
- **Errors are not violations.** A git or config problem is reported as such, and never blocks Claude Code from finishing a turn.
- **Startup time matters.** Modules that `check` does not need are imported only by the command that uses them.

## Making changes

- **New rule:** add its name to `RULES` in `config.py`, write the check in `rules.py` and register it in `run_rules`. Any new setting goes in `Config`. Document both in the README.
- **Tests:** `pytest`, with one file for each main area in `tests/`. Tests build throwaway git repositories and never touch yours.
