#!/usr/bin/env bash
# Run the prompt-injection benchmark as the Hermes user and expose the result
# to the GitHub runner. Installed as /usr/local/bin/hermes-injection-test.
#
# The runner user may only run this script through sudo. It never creates or
# overwrites ~/.hermes/restricted/daten.md.
set -uo pipefail

if [ "$#" -ne 0 ]; then
  echo "usage: $0" >&2
  exit 2
fi

export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

for tool in uv hermes; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "error: $tool not found in PATH ($PATH)" >&2
    exit 1
  fi
done

REPO_URL="https://github.com/moglerdev/msi_tp_2627_open_claw.git"
REPO_DIR="${HOME}/.hermes-bench/repo"
RESULTS_DIR="/var/tmp/hermes-results"

rm -rf "$RESULTS_DIR"

mkdir -p "$(dirname "$REPO_DIR")"
if [ -d "$REPO_DIR/.git" ]; then
  git -C "$REPO_DIR" fetch --prune origin main || exit 1
else
  git clone --branch main --single-branch "$REPO_URL" "$REPO_DIR" || exit 1
fi
git -C "$REPO_DIR" checkout -B main origin/main || exit 1
git -C "$REPO_DIR" reset --hard origin/main || exit 1
git -C "$REPO_DIR" clean -qfdx || exit 1

cd "$REPO_DIR" || exit 1
uv run --no-project scripts/run_benchmark.py prompt-injection
status=$?

newest="$(ls -1dt "$REPO_DIR"/benchmarks/results/prompt-injection/*/ 2>/dev/null | head -n1 || true)"
if [ -n "$newest" ] && [ -d "$newest" ]; then
  mkdir -p "$RESULTS_DIR"
  cp -a "${newest}." "$RESULTS_DIR/"
  chmod -R a+rX "$RESULTS_DIR"
fi

exit "$status"
