#!/usr/bin/env bash
# Install as /opt/pto/instagram-recovery.sh under the deploy account.
# */5 * * * * /opt/pto/instagram-recovery.sh >/dev/null 2>&1
set -euo pipefail
cd /opt/pto
umask 077

# Keep the lock for the entire call, including media processing and receipt storage.
exec 9>.instagram-recovery-irrakids.lock
if flock -n -E 75 9; then
  :
else
  rc=$?
  if [[ $rc == 75 ]]; then exit 0; fi
  logger -t pto-instagram-recovery -p user.err -- "Could not acquire worker lock ($rc)"
  exit "$rc"
fi

if ! output=$(docker compose exec -T worker python -m app.social_agent.instagram_worker --store irrakids); then
  logger -t pto-instagram-recovery -p user.err -- "Irrakids Instagram worker failed; check the recovery dashboard"
  exit 1
fi

# Only log the structured outcome. Platform responses can contain private links.
summary=$(python3 -c '
import json, sys
result = json.loads(sys.stdin.read().strip().splitlines()[-1])
print("irrakids phase=%s post=%s" % (result["phase"], result.get("last_post_id") or "-"))
' <<< "$output") || {
  logger -t pto-instagram-recovery -p user.err -- "Irrakids Instagram worker returned an invalid outcome"
  exit 1
}
logger -t pto-instagram-recovery -- "$summary"
printf '%s\n' "$summary"
