#!/usr/bin/env bash
# Runs ON THE HERMES HOST, started hourly by hermes-pull-deploy.timer.
# Installed to ~/.hermes-deploy/ by `infra/hermes/sync.sh install`.
#
# Fetches main of the public repo and, if infra/hermes/profiles/ differs from what was
# last deployed, applies it with ~/.hermes-deploy/sync.py receive (all files or none).
# Unchanged profiles are left alone, so a manual edit on the host survives until the
# next merge that touches profiles/. A failed apply is retried at the next run.
#
# Run it by hand:  systemctl --user start hermes-pull-deploy.service
# Log:             journalctl --user -u hermes-pull-deploy.service
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/moglerdev/msi_tp_2627_open_claw.git}"
BRANCH="${BRANCH:-main}"
base="$HOME/.hermes-deploy"
clone="$base/repo"
state="$base/deployed-tree"

if [[ ! -d "$clone/.git" ]]; then
  git clone --quiet --depth 1 --branch "$BRANCH" --filter=blob:none --sparse "$REPO_URL" "$clone"
  git -C "$clone" sparse-checkout set infra/hermes/profiles
fi
git -C "$clone" fetch --quiet --depth 1 origin "$BRANCH"
git -C "$clone" reset --quiet --hard FETCH_HEAD

commit="$(git -C "$clone" rev-parse --short HEAD)"
tree="$(git -C "$clone" rev-parse HEAD:infra/hermes/profiles)"
if [[ -f "$state" && "$(cat "$state")" == "$tree" ]]; then
  echo "main $commit: profiles unchanged, nothing to do"
  exit 0
fi

echo "main $commit: profiles changed, applying"
tar -C "$clone/infra/hermes/profiles" -cf - . | python3 "$base/sync.py" receive
echo "$tree" > "$state"
