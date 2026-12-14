#!/usr/bin/env bash
# Optional worker-side inbox monitor. Install only after connector deployment.
# Example cron: */5 * * * * /opt/pto/ads-connector-tick.sh
# Does not call AI models, change ads, or deliver external messages.
set -euo pipefail
cd /opt/pto
docker compose exec -T worker python -c '
import json, os, sys, urllib.request
key = (os.getenv("ADS_CONNECTOR_SCHEDULER_SECRET") or "").strip()
if len(key) < 32:
    sys.exit("ADS_CONNECTOR_SCHEDULER_SECRET must be configured in the worker")
req = urllib.request.Request(
    "http://127.0.0.1:8080/api/ads-connector/scheduler/tick",
    data=b"{}", method="POST",
    headers={"Content-Type": "application/json", "X-Ads-Connector-Key": key})
with urllib.request.urlopen(req, timeout=600) as response:
    body = json.load(response)
data = body.get("data", body)
events = data.get("new_events", 0)
failures = sum(item.get("status") == "error" for item in data.get("evaluations", []))
if failures:
    sys.exit("Ads monitor failed for %d account(s)" % failures)
if events:
    print("Ads monitor saved %d new inbox event(s)" % events)
'
