#!/usr/bin/env bash
# Sync the Hermes profiles in infra/hermes/profiles/ with the Hermes host.
#
#   infra/hermes/sync.sh diff  [profile …]   what would change on the host (default)
#   infra/hermes/sync.sh apply [profile …]   write it (live within seconds), keep a .bak
#   infra/hermes/sync.sh pull  [profile …]   copy the host's current files into the repo
#   infra/hermes/sync.sh install             put sync.py where the CI deploy key runs it
#                                            (after every change to sync.py)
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
    # The CI deploy key may only run this copy (forced command in authorized_keys), so a
    # change to sync.py reaches the host only through an admin running this.
    ssh "$target" "mkdir -p ~/.hermes-deploy && cat > ~/.hermes-deploy/sync.py && chmod 600 ~/.hermes-deploy/sync.py" < "$here/sync.py"
    echo "Installed ~/.hermes-deploy/sync.py on the host."
    ;;
  *)
    sed -n '2,12p' "$0"
    exit 2
    ;;
esac
