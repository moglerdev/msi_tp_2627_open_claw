#!/usr/bin/env bash
# Sync the Hermes profiles in infra/hermes/profiles/ with the Hermes host.
#
#   infra/hermes/sync.sh diff  [profile …]   what would change on the host (default)
#   infra/hermes/sync.sh apply [profile …]   write it (live within seconds), keep a .bak
#   infra/hermes/sync.sh pull  [profile …]   copy the host's current files into the repo
#   infra/hermes/sync.sh install             install/update the hourly pull-deploy timer
#                                            (after every change to these scripts)
#
# Needs HERMES_HOST and HERMES_USER (from the environment or the repo's .env).
# The real values (hosts, chat IDs, keys) never leave the host: sync.py fills them in
# there. Details: infra/hermes/README.md
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
repo="$(cd "$here/../.." && pwd)"
if [[ -z "${HERMES_HOST:-}" && -f "$repo/.env" ]]; then
  set -a && source "$repo/.env" && set +a
fi
: "${HERMES_HOST:?set HERMES_HOST (see .env.example)}"
target="${HERMES_USER:+$HERMES_USER@}$HERMES_HOST"

cmd="${1:-diff}"
shift || true
profiles=""
(($#)) && profiles="$(printf '%q ' "$@")"
stage='~/.cache/hermes-repo-sync' # on the host; expanded by the remote shell

case "$cmd" in
  diff | apply)
    tar -C "$here/profiles" -cf - . |
      ssh "$target" "rm -rf $stage && mkdir -p $stage && tar -xf - -C $stage"
    ssh "$target" "python3 - $cmd $stage $profiles" < "$here/sync.py"
    if [[ "$cmd" == apply ]]; then
      echo "The gateway re-reads changed profiles by itself; .bak files are in <profile>/backups/config/."
    fi
    ;;
  pull)
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    ssh "$target" "python3 - pull $profiles" < "$here/sync.py" | tar -xf - -C "$tmp"
    cp -r "$tmp"/. "$here/profiles/"
    git -C "$repo" status --short -- infra/hermes/profiles
    echo "Read 'git diff infra/hermes' before committing: the repo is public."
    ;;
  install)
    # Installs the hourly pull-deploy (script, sync.py, systemd user timer) on the host.
    # The timer only fetches profiles/, so a change to these files reaches the host only
    # through an admin running this after the merge.
    tar -C "$here" -cf - sync.py pull-deploy.sh deploy-now.sh hermes-pull-deploy.service hermes-pull-deploy.timer |
      ssh "$target" 'set -e
        mkdir -p ~/.hermes-deploy ~/.config/systemd/user
        tar -xf - -C ~/.hermes-deploy
        chmod 600 ~/.hermes-deploy/sync.py && chmod 700 ~/.hermes-deploy/pull-deploy.sh
        mv ~/.hermes-deploy/hermes-pull-deploy.service ~/.hermes-deploy/hermes-pull-deploy.timer ~/.config/systemd/user/
        mkdir -p ~/.hermes/bin && mv ~/.hermes-deploy/deploy-now.sh ~/.hermes/bin/ && chmod 700 ~/.hermes/bin/deploy-now.sh
        systemctl --user daemon-reload
        systemctl --user enable --now hermes-pull-deploy.timer
        systemctl --user list-timers hermes-pull-deploy.timer --no-pager'
    ;;
  *)
    sed -n '2,12p' "$0"
    exit 2
    ;;
esac
