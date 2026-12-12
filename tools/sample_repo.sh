#!/usr/bin/env bash
# Create a throwaway repository for CI to run agentleash against.
#   main  has a source file and its test
#   good  makes a small, safe edit
#   bad   deletes the test
# Usage: tools/sample_repo.sh EMPTY_DIR
set -euo pipefail

dir=${1:?usage: sample_repo.sh EMPTY_DIR}
mkdir -p "$dir"
if [ -n "$(ls -A "$dir")" ]; then
  echo "sample_repo.sh: $dir is not empty" >&2
  exit 2
fi

git init -q -b main "$dir"
cd "$dir"
git config user.name ci
git config user.email ci@example.com

mkdir src tests
printf 'def add(a, b):\n    return a + b\n' > src/app.py
printf 'from src.app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n' > tests/test_app.py
git add -A
git commit -q -m "add app and test"

git checkout -q -b good
printf 'def add(a, b):\n    """Return the sum."""\n    return a + b\n' > src/app.py
git commit -q -am "document add"

git checkout -q main
git checkout -q -b bad
git rm -q tests/test_app.py
git commit -q -m "remove the test"

git checkout -q main
