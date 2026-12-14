#!/usr/bin/env bash
# The rolling draft scheduler and approved-delivery worker each run every five minutes.
# An operator start shares the draft lock.
set -euo pipefail
cd /opt/pto
umask 077

case "${1:-}" in
  draft) mode=draft; args=() ;;
  prepare-today) mode=draft; args=(--prepare-today) ;;
  approved) mode=approved; args=(--deliver-approved) ;;
  *) echo 'Expected draft, prepare-today or approved' >&2; exit 2 ;;
esac

exec 9>".sendo-social-$mode.lock"
if ! flock -n 9; then exit 0; fi
if ! output=$(docker compose exec -T worker python -m app.social_agent.sendo_worker "${args[@]}"); then
  logger -t pto-sendo-social -p user.err -- "Sendo $mode run failed"
  exit 1
fi
summary=$(python3 -c '
import json, sys
record = json.loads(sys.stdin.read().strip().splitlines()[-1])
print("status=%s draft=%s" % (record["status"], record.get("id") or "-"))
' <<< "$output")
logger -t pto-sendo-social -- "$mode $summary"
printf '%s %s\n' "$mode" "$summary"
