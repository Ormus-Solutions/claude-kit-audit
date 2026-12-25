#!/usr/bin/env bash
# The gate: the tests (standard library only, on invented data in temporary folders), then a scan
# of the tracked files for home paths, private addresses and mail addresses. Needs python3 and git.
set -euo pipefail
cd "$(dirname "$0")/.."

out=$(PYTHONPATH=src:tests python3 -m unittest discover -s tests 2>&1) || { echo "$out"; exit 1; }
ran=$(echo "$out" | sed -n 's/^Ran \([0-9]*\) tests.*/\1/p')
[ -n "$ran" ] && [ "$ran" -gt 0 ] || { echo "$out"; echo "check: no tests ran"; exit 1; }

if command -v ruff >/dev/null 2>&1; then
  ruff check -q src tests
  ruff format -q --check src tests
  lint="ruff clean"
else
  lint="ruff not installed, lint skipped"
fi

pattern='/home/[a-z]|/Users/[A-Za-z]|\b100\.[0-9]+\.[0-9]+\.[0-9]+|\b192\.168\.|\b10\.[0-9]+\.[0-9]+\.[0-9]+|[A-Za-z0-9._-]+@[A-Za-z0-9-]+\.[a-z]{2,}'
if hits=$(git ls-files -z | xargs -0 grep -nIE "$pattern" -- 2>/dev/null | grep -v '^scripts/check.sh:'); then
  echo "$hits"
  echo "check: private-looking text in tracked files"
  exit 1
fi

echo "check: $ran tests ok, $lint, scrub clean"
