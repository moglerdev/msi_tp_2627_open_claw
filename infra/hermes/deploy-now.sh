#!/usr/bin/env bash
# Runs ON THE HERMES HOST as the quick command /deploy of the main bot (default/config.yaml).
# Installed to ~/.hermes/bin/ by `infra/hermes/sync.sh install`.
#
# Starts the same pull-deploy the hourly timer runs (fetch main, apply profiles/ if they
# changed) and prints that run's log as the chat reply. systemd runs one at a time, so
# this never races the timer.
set -uo pipefail

unit=hermes-pull-deploy.service
if systemctl --user start "$unit"; then
  result="✅ Deploy check done"
else
  result="❌ Deploy failed (old files kept)"
fi
id="$(systemctl --user show -p InvocationID --value "$unit")"
echo "$result"
journalctl --user "_SYSTEMD_INVOCATION_ID=$id" -o cat --no-pager 2>/dev/null |
  grep -vE '^(warning: filtering|$)' | tail -n 15
