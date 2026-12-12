#!/bin/sh
# Install agentleash with the best tool available: uv, then pipx, then pip --user.
# Never uses sudo and prints each command before running it.
#
#   curl -fsSL https://raw.githubusercontent.com/rkeshri04/agentleash/main/install.sh | sh
#
# Environment:
#   AGENTLEASH_VERSION   install this release instead of the latest (for example 1.2.0)
#   AGENTLEASH_METHOD    force one of: uv, pipx, pip
#   AGENTLEASH_DRY_RUN   set to 1 to print the command without running it
#   AGENTLEASH_PACKAGE   install this requirement or wheel instead of agentleash-cli (for testing)
#
# Exit codes: 0 installed, 1 failed or nothing to install with, 2 bad configuration.

set -eu

say() { printf '%s\n' "$*"; }
fail() { printf 'agentleash install: %s\n' "$*" >&2; exit 1; }

if [ -n "${AGENTLEASH_PACKAGE:-}" ]; then
  package=$AGENTLEASH_PACKAGE
elif [ -n "${AGENTLEASH_VERSION:-}" ]; then
  package="agentleash-cli==$AGENTLEASH_VERSION"
else
  package=agentleash-cli
fi

have() { command -v "$1" >/dev/null 2>&1; }

# The first python3 (or python) that is 3.10+, which is what the package requires.
find_python() {
  for candidate in python3 python; do
    if have "$candidate" && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
      printf '%s' "$candidate"
      return 0
    fi
  done
  return 1
}

python=$(find_python || true)

method=${AGENTLEASH_METHOD:-}
if [ -z "$method" ]; then
  if have uv; then method=uv
  elif have pipx; then method=pipx
  elif [ -n "$python" ]; then method=pip
  fi
fi

case "$method" in
  uv)   have uv   || { say "agentleash install: uv is not installed" >&2; exit 2; } ;;
  pipx) have pipx || { say "agentleash install: pipx is not installed" >&2; exit 2; } ;;
  pip)  [ -n "$python" ] || { say "agentleash install: Python 3.10 or newer is not installed" >&2; exit 2; } ;;
  "")
    fail "found none of uv, pipx or Python 3.10+.
Install one, then run this again:
  uv:     https://docs.astral.sh/uv/getting-started/installation/
  Python: https://www.python.org/downloads/"
    ;;
  *) say "agentleash install: AGENTLEASH_METHOD must be uv, pipx or pip, not '$method'" >&2; exit 2 ;;
esac

case "$method" in
  uv)   set -- uv tool install --force "$package" ;;
  pipx) set -- pipx install --force "$package" ;;
  pip)  set -- "$python" -m pip install --user --upgrade "$package" ;;
esac

say "Installing with $method:"
say "  $*"
if [ "${AGENTLEASH_DRY_RUN:-}" = 1 ]; then
  say "Dry run: nothing was installed."
  exit 0
fi

if ! "$@"; then
  hint="Try another method with AGENTLEASH_METHOD=uv|pipx|pip."
  if [ "$method" = pip ]; then
    hint="pip may refuse to install into a system-managed Python. Install uv or pipx and run this again."
  fi
  fail "the install command failed. $hint"
fi

# Where the chosen tool puts the command, in case it is not on PATH yet.
case "$method" in
  pip) bin_dir=$("$python" -c 'import sysconfig; print(sysconfig.get_path("scripts", "posix_user"))') ;;
  uv)  bin_dir=${UV_TOOL_BIN_DIR:-${XDG_BIN_HOME:-$HOME/.local/bin}} ;;
  *)   bin_dir=${PIPX_BIN_DIR:-$HOME/.local/bin} ;;
esac

if have agentleash; then
  command=agentleash
elif [ -x "$bin_dir/agentleash" ]; then
  command=$bin_dir/agentleash
else
  fail "installed, but the agentleash command was not found in $bin_dir"
fi

"$command" --version || fail "installed, but '$command --version' failed"

if [ "$command" != agentleash ]; then
  say ""
  say "$bin_dir is not on your PATH, so your shell cannot find agentleash yet."
  case "$method" in
    uv)   say "Fix it with: uv tool update-shell" ;;
    pipx) say "Fix it with: pipx ensurepath" ;;
    *)    say "Add this to your shell profile: export PATH=\"$bin_dir:\$PATH\"" ;;
  esac
  say "Then open a new terminal."
fi

say ""
say "Next: cd into a git repository and run: agentleash init"
