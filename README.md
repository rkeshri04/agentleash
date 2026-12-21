<div align="center">

<img src="https://raw.githubusercontent.com/rkeshri04/agentleash/main/assets/logo.svg" width="72" alt="">

# agentleash

**Keep your coding agent on a leash.**

[**rkeshri04.github.io/agentleash**](https://rkeshri04.github.io/agentleash/)

Catches deleted tests, dropped error handling, unused dependencies and oversized diffs before they are committed.

[![PyPI](https://img.shields.io/pypi/v/agentleash-cli?color=2740ff)](https://pypi.org/project/agentleash-cli/)
[![npm](https://img.shields.io/npm/v/agentleash-cli?color=cb3837)](https://www.npmjs.com/package/agentleash-cli)
![Python](https://img.shields.io/badge/python-%E2%89%A5_3.10-3776ab)
![Dependencies](https://img.shields.io/badge/dependencies-0-2ea44f)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](https://github.com/rkeshri04/agentleash/blob/main/LICENSE)

[Install](#install) · [Setup](#set-up-a-repository) · [Rules](#rules) · [CI](#run-it-in-ci) · [Configuration](#configuration) · [Limits](#limits)

<br>

<img src="https://raw.githubusercontent.com/rkeshri04/agentleash/main/assets/blocked-commit.svg" width="900" alt="A blocked git commit: agentleash reports a removed error handling block, a removed test check and an added package that no code uses">

</div>

## Why

A coding agent can remove a test assertion, drop an error handler and add a package it never imports, all in one diff that is easy to skim past. agentleash checks for that. Each finding is one line, so the agent can read it and correct itself.

## Features

- **Fixes in the same session.** When Claude Code finishes a turn, the uncommitted changes are checked and Claude is sent back to fix blocking problems.
- **Works with any agent.** A git pre-commit hook runs the same checks at commit time, whichever agent or person made the change.
- **Hard to switch off quietly.** Claude Code has to ask you before it uses the usual routes around the checks.
- **Deterministic.** Plain rules over `git diff`. No LLM calls, no network.
- **Fast.** Typically under 100ms. Diffs that add dependencies take a little longer, because your source is searched for imports.
- **No dependencies.** Python 3.10+ standard library and `git`.
- **Runs in CI too**, as a GitHub Action or a pre-commit framework hook.

To see a sample report without touching a repository, run `uvx --from agentleash-cli agentleash demo` or `npx agentleash-cli demo`.

## Install

You need Python 3.10 or newer and `git`. Pick any one:

| Tool | Command |
| :--- | :--- |
| npm | `npm install -g agentleash-cli` |
| Homebrew | `brew tap rkeshri04/agentleash && brew install agentleash-cli` |
| uv | `uv tool install agentleash-cli` |
| pipx | `pipx install agentleash-cli` |
| pip | `python3 -m pip install --user agentleash-cli` |
| Script (macOS, Linux) | `curl -fsSL https://raw.githubusercontent.com/rkeshri04/agentleash/main/install.sh \| sh` |
| Script (Windows PowerShell) | `irm https://raw.githubusercontent.com/rkeshri04/agentleash/main/install.ps1 \| iex` |

The scripts use the first of uv, pipx and `pip --user` that they find, print the command before running it, and never use `sudo`. The npm package is a thin launcher that runs the same Python code, so it also needs Python 3.10+.

The hooks call `agentleash` by name, so it must stay on your `PATH`. A one-off `uvx` or `npx` run is not enough for `agentleash init`. If your shell cannot find `agentleash` after installing, run `uv tool update-shell` or `pipx ensurepath`, then open a new terminal.

## Set up a repository

```console
$ cd your-project
$ agentleash init
agentleash init: /path/to/your-project (Python)
  created   .agentleash.json
  created   .git/hooks/pre-commit
  created   .claude/settings.json (Stop and PreToolUse hooks)

To change what gets blocked, edit .agentleash.json:
  rules          "block" stops the commit, "warn" only tells you, "off" skips
  max_lines      how many lines one commit may change
  max_new_files  how many files one commit may add
```

In a repository with at least 10 commits, `init` also shows how your recent ones compare with the line limit, so you can tell whether it suits you. It changes nothing:

```
In your last 100 commits, 8 changed more than 500 lines.
Half changed 90 or fewer.
```

That is the whole setup. From now on:

| When | What happens |
| :--- | :--- |
| `git commit` | Staged changes are checked. A problem blocks the commit. |
| Claude Code finishes a turn | All uncommitted work is checked, new files included. Claude is sent back once to fix blocking problems; if they remain, you are warned. |
| Claude Code runs `git commit --no-verify` or `-n` | The command is blocked. |
| Claude Code tries to weaken the checks | You are asked to approve it first (see below). |

Claude Code shows you a permission prompt before it:

- runs a command that sets `AGENTLEASH_ALLOW` or changes git's `core.hooksPath`
- edits `.agentleash.json`, `.claude/settings.json`, `.claude/settings.local.json`, `.git/config` or the pre-commit hook with its file tools

An approval covers that one action; the next attempt asks again. Where nobody can answer, such as `claude -p`, the action is denied.

<img src="https://raw.githubusercontent.com/rkeshri04/agentleash/main/assets/claude-code-prompt.png" width="555" alt="Claude Code asking for approval before Claude raises max_lines from 250 to 1000 in .agentleash.json">

`init` is safe to run again. It keeps your existing config, pre-commit hook and Claude Code settings, and reports any file it cannot change safely instead of overwriting it. Husky, `core.hooksPath` and linked worktrees are supported.

With lefthook or the pre-commit framework, which regenerate git's hook, `init` leaves their files alone and prints the exact lines to add to `lefthook.yml` (or `.toml`, `.json`) or `.pre-commit-config.yaml`. Run `agentleash doctor` afterwards to confirm commits are checked.

**If you set up Husky or change git's hooks folder later, run `agentleash init` again.** The check stays in the old folder, which git no longer reads, so commits go unchecked without any message. In Claude Code you are warned about this at the end of a turn.

Commit `.agentleash.json` and `.claude/settings.json` to share the setup. The pre-commit hook lives in your local clone, so unless your hooks directory is committed (as with Husky), each contributor runs `agentleash init` once.

## Run it in CI

The same check runs in GitHub Actions and in the pre-commit framework.

**GitHub Actions** compares a pull request with its base branch and fails the job when a rule blocks:

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- uses: rkeshri04/agentleash@v1.0.4
```

`fetch-depth: 0` is required so the base branch exists in the clone; without it the action exits `2` and says so. Inputs: `base` (a ref to compare with, default the pull request's base), `package` (pin a version with `agentleash-cli==1.0.4`) and `working-directory`.

**pre-commit framework**, as an alternative to the snippet `init` prints:

```yaml
repos:
  - repo: https://github.com/rkeshri04/agentleash
    rev: v1.0.4
    hooks:
      - id: agentleash
```

Add `args: [--base, origin/main]` with `stages: [pre-push]` to check a whole branch on push.

## Rules

| Rule | Fails when |
| :--- | :--- |
| `budget` | Added plus removed lines exceed `max_lines`, or new files exceed `max_new_files`. |
| `deleted` | A test assertion or error handler is removed without a replacement in the same file, or a top-level Python `def`/`class` or JS/TS `export function`/`class`/`const` disappears. |
| `deps` | A package added to `package.json`, `requirements*.txt` or `pyproject.toml` is not imported anywhere. |

Binary files, minified bundles (`*.min.js`, `*.min.css`) and these lockfiles are never counted: `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `uv.lock`, `poetry.lock`, `Cargo.lock`.

Assertions and error handlers are detected in Python, JavaScript, TypeScript (including Vue and Svelte), Java, Kotlin, C#, PHP, Scala and Swift. Common tools that are run rather than imported, such as `pytest`, `ruff`, `eslint` or `typescript`, are not reported as unused.

## Choosing how strict each rule is

Set each rule's level under `rules` in `.agentleash.json`. For example, to be told about unused packages without being stopped:

```json
{ "rules": { "deps": "warn" } }
```

| Level | Effect |
| :--- | :--- |
| `block` | The finding stops the commit. This is the default for every rule. |
| `warn` | The finding is shown, marked `(warning)`, and the commit goes through. |
| `off` | The rule does not run. |

Rules you leave out stay at `block`. The change applies on the next check. VS Code usually hides the output of a successful commit, so warnings are easy to miss there.

## Allowing an intentional change

To skip rules for one commit, name them in `AGENTLEASH_ALLOW`, as a comma-separated list or `all`:

```sh
AGENTLEASH_ALLOW=budget git commit -m "split the client module"
```

Skipped rules are always announced with a `[BYPASSED]` line. When Claude Code runs such a command, you are asked to approve it.

## Commands

| Command | Does |
| :--- | :--- |
| `agentleash check` | Check staged changes (same as `--staged`). |
| `agentleash check --unstaged` | Check unstaged edits to tracked files. Untracked files are not included. |
| `agentleash check --base BRANCH` | Check the commits since `HEAD` forked from `BRANCH`, for CI or pre-review. |
| `agentleash check --json` | Print the result as JSON on stdout, for CI. Exit codes do not change. |
| `agentleash init` | Set up the config and hooks. |
| `agentleash doctor` | Check the install, config and hooks, and print the fix for each problem. Exits `0` healthy, `1` problems, `2` git error. |
| `agentleash completions bash\|zsh\|fish` | Print a shell completion script. |
| `agentleash demo` | Print a sample report. |

| Exit code | Meaning |
| :--- | :--- |
| `0` | Passed, possibly with warnings, or the failing rules were bypassed |
| `1` | A rule at `block` found a problem |
| `2` | Git, configuration or usage error |

In CI, fetch enough history to reach the merge base, then run for example `agentleash check --base origin/main`.

Color is used only in a terminal; set `NO_COLOR` to turn it off.

## Configuration

`.agentleash.json` in the repository root. Every key is optional, and these are the defaults:

```json
{
  "rules": { "budget": "block", "deleted": "block", "deps": "block" },
  "max_lines": 500,
  "max_new_files": 10,
  "budget_ignore": [],
  "ignore_deps": []
}
```

| Key | Meaning |
| :--- | :--- |
| `rules` | `block`, `warn` or `off` for each rule ([above](#choosing-how-strict-each-rule-is)) |
| `max_lines` | Most added plus removed lines in one diff |
| `max_new_files` | Most newly created files in one diff |
| `budget_ignore` | Files that `budget` does not count, such as `["*.md", "docs/*"]`. The other rules still check them. |
| `ignore_deps` | Package names or globs that `deps` should skip, such as `["@acme/*"]` |

In `budget_ignore`, patterns match the path from the repository root, `*` also crosses `/`, and matching is case-sensitive. So `*.md` covers every Markdown file, while `docs/*` covers only the top-level `docs` folder.

An unknown key or a wrong type is an error, so typos do not silently fall back to the defaults.

## Limits

agentleash catches careless changes. It is not a security boundary.

- The prompts catch the direct routes only. An agent with shell access can still get around them, for example by rewriting `.agentleash.json` with a shell command or hiding a command in a script.
- The rules are line-based heuristics, not parsers. Text in multi-line strings or block comments can be read as code.
- The rules check that something is there, not that it is any good: `assert True` can stand in for a real assertion, and an import that is never used counts as using the package.
- Moving assertions or error handlers to another file counts as deleting them. So does moving a function or class, unless the old file imports it back. Bypass `deleted` for that commit. Renaming a whole file is fine.
- Imports in notebooks are not seen, and compiled `requirements.txt` files get their transitive packages flagged. Use `ignore_deps` where needed.

## Uninstall

1. Delete the `# >>> agentleash >>>` block from your pre-commit hook.
2. Remove the `agentleash hook` entries from `.claude/settings.json`.
3. Delete `.agentleash.json`, then remove the tool the way you installed it: `uv tool uninstall agentleash-cli`, `pipx uninstall agentleash-cli`, `python3 -m pip uninstall agentleash-cli`, `brew uninstall agentleash-cli` or `npm uninstall -g agentleash-cli`.

## Development

```sh
pip install -e ".[dev]"
pytest
```

If the report format changes, regenerate the terminal image with `python3 tools/screenshots.py terminal`.

[architecture.md](https://github.com/rkeshri04/agentleash/blob/main/architecture.md) explains how the code is organized.

## License

[MIT](https://github.com/rkeshri04/agentleash/blob/main/LICENSE)
