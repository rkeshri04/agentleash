# diffguard

A guardrail for AI-written diffs. It stops coding agents from shipping bloated changes, deleting tests and error handlers, or adding dependencies they never use.

- **Deterministic:** plain rules over `git diff`. No LLM calls, no network.
- **Fast:** typically under 100ms. Diffs that add dependencies take a little longer, because your source is searched for imports.
- **No dependencies:** Python 3.10+ standard library and `git`.

## Install

```sh
uv tool install git+https://github.com/rkeshri04/diffguard
# or
pipx install git+https://github.com/rkeshri04/diffguard
```

The hooks call `diffguard` by name, so it must stay on your `PATH`. A one-off `uvx` run is not enough for `diffguard init`.

## Set up a repository

```console
$ cd your-project
$ diffguard init
diffguard init: /path/to/your-project (Python)
  created   .diffguard.json
  created   .git/hooks/pre-commit
  created   .claude/settings.json (Stop and PreToolUse hooks)
```

That is the whole setup. From now on:

| When | What happens |
| :--- | :--- |
| `git commit` | Staged changes are checked. A violation blocks the commit. |
| Claude Code finishes a turn | All uncommitted work is checked, new files included. Claude is sent back once to fix violations; if they remain, you are warned. |
| Claude Code runs `git commit --no-verify` or `-n` | The command is blocked. |

`init` is safe to run again. It keeps your existing config, pre-commit hook and Claude Code settings, and reports any file it cannot change safely instead of overwriting it. Husky, `core.hooksPath` and linked worktrees are supported.

Commit `.diffguard.json` and `.claude/settings.json` to share the setup. The pre-commit hook lives in your local clone, so unless your hooks directory is committed (as with Husky), each contributor runs `diffguard init` once.

## What a failure looks like

An agent "fixes" a test by removing the assertion, drops an error handler, and adds a package it never imports:

```console
$ git commit -m "fix timeout"
diffguard: 3 violations in staged changes
[deleted] client.py: 1 error handler deleted: line 4 `except TimeoutError:`
[deleted] tests/test_client.py: 1 test assertion deleted: line 5 `assert fetch("x") is None`
[deps] requirements.txt:1: new dependency `requests` is never imported; remove it or add the code that uses it
Fix the violations above. If a change is intentional, ask the user to approve DIFFGUARD_ALLOW=deleted,deps
```

Each finding is one line, so an agent can read it and correct itself. Run `diffguard demo` to see a sample report without touching a repository.

## Rules

| Rule | Fails when |
| :--- | :--- |
| `budget` | Added plus removed lines exceed `max_lines`, or new files exceed `max_new_files`. |
| `deleted` | A test assertion or error handler is removed without a replacement in the same file, or a top-level Python `def`/`class` or JS/TS `export function`/`class`/`const` disappears. |
| `deps` | A package added to `package.json`, `requirements*.txt` or `pyproject.toml` is not imported anywhere. |

Binary files, minified bundles (`*.min.js`, `*.min.css`) and these lockfiles are never counted: `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `uv.lock`, `poetry.lock`, `Cargo.lock`.

Assertions and error handlers are detected in Python, JavaScript, TypeScript (including Vue and Svelte), Java, Kotlin, C#, PHP, Scala and Swift. Common tools that are run rather than imported, such as `pytest`, `ruff`, `eslint` or `typescript`, are not reported as unused.

## Allowing an intentional change

Name the rules to skip in `DIFFGUARD_ALLOW`, as a comma-separated list or `all`:

```sh
DIFFGUARD_ALLOW=budget git commit -m "split the client module"
```

Skipped rules are always announced with a `[BYPASSED]` line.

## Commands

| Command | Does |
| :--- | :--- |
| `diffguard check` | Check staged changes (same as `--staged`). |
| `diffguard check --unstaged` | Check unstaged edits to tracked files. Untracked files are not included. |
| `diffguard check --base BRANCH` | Check the commits since `HEAD` forked from `BRANCH`, for CI or pre-review. |
| `diffguard init` | Set up the config and hooks. |
| `diffguard demo` | Print a sample report. |

| Exit code | Meaning |
| :--- | :--- |
| `0` | Passed, or the failing rules were bypassed |
| `1` | Rule violation |
| `2` | Git, configuration or usage error |

In CI, fetch enough history to reach the merge base, then run for example `diffguard check --base origin/main`.

Color is used only in a terminal; set `NO_COLOR` to turn it off.

## Configuration

`.diffguard.json` in the repository root. Every key is optional, and these are the defaults:

```json
{
  "max_lines": 250,
  "max_new_files": 5,
  "ignore_deps": []
}
```

| Key | Meaning |
| :--- | :--- |
| `max_lines` | Most added plus removed lines in one diff |
| `max_new_files` | Most newly created files in one diff |
| `ignore_deps` | Package names or globs that `deps` should skip, such as `["@acme/*"]` |

An unknown key or a wrong type is an error, so typos do not silently fall back to the defaults.

## Limits

diffguard catches careless changes. It is not a security boundary.

- An agent with shell access can get around it, for example by setting `DIFFGUARD_ALLOW`, editing `.diffguard.json` or changing git's hooks path.
- The rules are line-based heuristics, not parsers. Text in multi-line strings or block comments can be read as code.
- Moving code to another file counts as deleting it; bypass `deleted` for that commit.
- Imports in notebooks are not seen, and compiled `requirements.txt` files get their transitive packages flagged. Use `ignore_deps` where needed.

## Uninstall

1. Delete the `# >>> diffguard >>>` block from your pre-commit hook.
2. Remove the `diffguard hook` entries from `.claude/settings.json`.
3. Delete `.diffguard.json`, then run `uv tool uninstall diffguard` or `pipx uninstall diffguard`.

## Development

```sh
pip install -e ".[dev]"
pytest
```

[architecture.md](architecture.md) explains how the code is organized.
