# Ads Manager ChatGPT connector

Deployed and verified on 2026-11-03 at `https://pt.chattbase.site/ads-mcp`,
release `ads-connector-20261103-2235`. Public HTTPS acceptance passed OAuth
PKCE, refresh/revocation, account denial, all 22 tools and a real Meta read
(546 campaigns in the default Irrakids account, USD at verification time).
The existing system administrator has grants for the connected Irrakids,
Irranova, M9 and MMD accounts. A five-minute worker inbox tick is installed.
No ad delivery, budgets or business records were changed by deployment.

Follow-up release `ads-connector-csp-20261103` fixes Chrome's OAuth callback
navigation. The sign-in page's `form-action` now permits the exact registered
callback as well as its own origin. A real Chrome regression reproduced the
blocked redirect before the fix and reached ChatGPT's callback afterward;
27 targeted authentication/integration checks passed. Cookie, PKCE, expiry,
callback-allowlist and single-use-code checks are retained.

ChatGPT discovered the OAuth endpoints, DCR registration and all four scopes.
Its connection form is prepared; creating the personal plugin and completing
the browser's admin sign-in remain user steps. ChatGPT notifications remain
paused pending that connection. The deployment record and live acceptance
evidence are in `output/ads-manager-connector/`.

The connector runs inside the existing FastAPI app at `/ads-mcp`. It uses a
small stateless Streamable HTTP transport, OAuth with PKCE, explicit tool
schemas and the existing Meta/Shopify/analyzer services. It adds no runtime
dependencies and does not replace the dashboard or its existing authentication.
Both modern `2026-07-28` discovery and legacy `2025-11-25`, `2025-06-18`, and
`2025-03-26` initialization are supported. Long analyses return job IDs to poll.

Where the existing application-wide operator gate is installed, five exact
OAuth/scheduler paths are registered as handlers that verify their own access.
OAuth keeps its callback, PKCE, consent, rate and token checks; scheduler ticks
keep their worker/secret checks. Other API routes retain the existing gate.

## What it can do

| Area | Coverage |
|---|---|
| Performance | Account-scoped campaign summaries, filtering/pagination, campaign/ad-set context and optional Shopify UTM attribution. |
| Daily metrics and orders | Exact-date daily Meta insights and Shopify product total/paid/fulfilment summaries with distinct denominators. |
| Store data | Mappings, owners/suppliers, lifecycle records, settings, cost inputs, saved profit cards, recommendations and incoming purchase orders. |
| Products | Shopify product/variant inventory, MAD cost inputs and saved owner reports. |
| AI analyzer | Start campaign/group, selected owner/product, or account portfolio analysis; poll actual persisted jobs; fetch saved reports. Uses existing server AI configuration and usage. Owner analysis uses its fixed last-five-day window. |
| Meta actions | Preview and execute campaign/ad-set ACTIVE or PAUSED changes after entity-account verification. ACTIVE may incur ad spend. |
| App administration | Product/collection mapping; owner/supplier/availability/lifecycle fields; append timeline notes; analysis checkboxes; costs and USD/MAD input rate; analyzer settings; lifecycle instructions; default account; targeted recommendation completion. |
| More dashboard actions | Exact single-note deletion, connector-owned owner-job cancellation, campaign profit-snapshot create/refresh/delete and verified saved product-snapshot read/delete. Mutations require a previously read exact state hash and a stable request UUID. |
| Monitoring | Persistent per-admin/account metric rules, breach/recovery inbox, missing-data/sample guards, cooldown and deduplication; optional authenticated worker ticks. |
| Audit | Durable UUID-bound action and AI-job history, exact request-ID lookup, uncertain-outcome reconciliation. |

Use the tool's advertised schemas as the authority for available operations.
Live Meta budgets, targeting, bidding, creative/ad-level edits, billing,
membership/security administration and external notification delivery are not
implemented. Existing dashboard budget/targeting timeline entries are notes,
not actual provider mutations. No tool automatically executes a recommendation.
Product profit-snapshot creation/refresh and separate action-task generation or
clearing are unavailable in this connector. Their legacy implementations need
additional account/job scoping first. Portfolio analysis retains its existing
recommendation-generation behavior.

Spend and cost per purchase use the Meta account's currency; CPP is explicitly
`spend / Meta purchases`, unknown when the denominator is zero or missing.
Reports label account reporting timezone separately from Casablanca date
selection. The operational campaign view excludes archived campaigns; it is
not a full historical spend ledger. Meta purchases, UTM-attributed Shopify
orders, store-wide product orders, paid orders and paid/delivered COD outcomes
must be described separately. Saved profit snapshots retain the app's own
assumptions; do not present them as audited net profit.

## Server configuration

Configure the existing production runtime environment through its normal
secret/configuration process. Do not put credentials or real grant files into
Git or this plugin bundle.

```dotenv
ADS_CONNECTOR_ENABLED=1
ADS_CONNECTOR_PUBLIC_URL=https://pt.chattbase.site
ADS_CONNECTOR_GRANTS={"admin@example.test":{"stores":{"irrakids":["123"],"irranova":["456"]},"scopes":["ads:read","ads:analyze","ads:write","ads:monitor"]}}
ADS_CONNECTOR_REDIRECT_URIS=["https://chatgpt.com/connector_platform_oauth_redirect"]
```

The email must already be present in `SYSTEM_ADMIN_USERS`. IDs are explicit
Meta account IDs (numeric or `act_`-prefixed). Unknown users, unspecified
stores/accounts and missing grants are denied. Store grants authorize that
store's saved business records and Shopify data; account restrictions constrain
Meta access. Do not grant a store to someone who should see only a subset of
that store's saved records.

Scopes are `ads:read`, `ads:analyze`, `ads:write`, and `ads:monitor`. The packaged
full-admin plugin requests all four. A read-only distribution should request
only `ads:read` in its manifest and grant. Grants/admin status are rechecked on
every request; existing sessions cannot gain scopes beyond original consent.
Opaque access tokens expire in one hour, with rotating refresh tokens bounded
by a thirty-day session. Revocation or refresh-token replay invalidates the
session. Token values are stored only as hashes. Development signing defaults
from the legacy dashboard are never accepted as connector credentials.

OAuth dynamic registration accepts only exact configured callback URLs. Use the
callback shown by the actual host's connection form; add it explicitly if it
differs from the default. Never use wildcard callback URLs. Loopback HTTP
requires both an exact configured callback and the explicit development-only
`ADS_CONNECTOR_ALLOW_LOOPBACK=1` flag. Browser-origin additions, if required,
are explicit comma-separated origins in `ADS_CONNECTOR_ALLOWED_ORIGINS`.

New connector records live in `ads_connector_records` on the app's existing
database. Schema creation is lazy and serialized for PostgreSQL. Include this
table in normal database backups. Expiring OAuth/preview/rate/alert records
can be removed with `storage.cleanup_expired`; action audits intentionally
persist. SQLite tests cover atomic uniqueness, consume and CAS semantics;
production PostgreSQL behavior still needs deployment acceptance checks.

## Deployment without shipping unrelated local edits

This checkout already contained unrelated changes. Use the prepared overlay
bundle and `deploy/install-ads-connector.py`; do not push the complete local
checkout just to deploy this feature. The installer checks required existing
service functions, compiles every connector file, backs up source on apply,
copies only connector files, and inserts router registrations before static
mounts. It does not ship the local `main.py` or change runtime configuration.

From an extracted bundle on the server:

```bash
python3 deploy/install-ads-connector.py --source-root /opt/pto/src
# After reviewing the READY report and authorizing the release:
python3 deploy/install-ads-connector.py --source-root /opt/pto/src --apply
```

Then use the existing fail-closed image build/release process in
`deploy/README.md`, preserving the current frontend and running worker split.
Keep `WORKER_LOOPS=0` on web and exactly one worker. Configure the grant
environment before enabling the connector. Rollback uses the prior image and
the timestamped source backup; disabling `ADS_CONNECTOR_ENABLED` immediately
hides the connector without touching existing dashboard functionality.

## ChatGPT connection

After deployment, the endpoint to register is
`https://pt.chattbase.site/ads-mcp`, with OAuth and dynamic registration.
Discovery:

- `/.well-known/oauth-authorization-server`
- `/.well-known/oauth-protected-resource/ads-mcp`

The portable plugin package is `plugins/ads-manager/` with root `plugin.json`
and `mcp.json`. It is prepared for registration/import; it has no invented
registered app ID and is not automatically installed or published. Connection
requires signing in through the browser with a configured app administrator.
See [OpenAI's connection guide](https://developers.openai.com/plugins/deploy/connect-chatgpt)
and [plugin packaging reference](https://developers.openai.com/plugins/build/plugins).

Acceptance after connecting: scan tools, confirm grants in
`workspace_capabilities`, read an overview, run a requested analysis and poll
to completion, create/check a test alert, then preview a harmless approved
record update. Test entity-account denial and a replay of the same action UUID.
Live Meta status changes require a deliberately selected campaign/ad set.

## Alerts and schedules

Metric rules support spend, computed CPP, Meta purchases, Meta CTR and spend
without a Meta purchase. They preserve account currency/reporting timezone;
missing metrics do not count as zero or trigger a false recovery. New breaches
and recoveries are persisted in a ninety-day inbox; unchanged conditions stay
quiet. Monitoring never calls an AI model or changes an ad.

For unattended checks, set a random `ADS_CONNECTOR_SCHEDULER_SECRET` of at least
32 characters in the worker, copy `deploy/ads-connector-tick.sh` to
`/opt/pto/ads-connector-tick.sh`, and install the desired cron schedule only as
part of the authorized release. The script calls worker loopback with the
secret in `X-Ads-Connector-Key`; web rejects ticks. For example, every five
minutes:

```cron
*/5 * * * * /opt/pto/ads-connector-tick.sh
```

The plugin can read the inbox when invoked. Background inbox creation is not
a proactive ChatGPT push notification. A separately requested host automation
can poll for new alerts and notify on changes; email/WhatsApp/webhook delivery
needs its own selected integration and authorization.

## Verification

Run tests with an isolated database and disabled background loops:

```powershell
$env:PYTHONPATH = "backend"
$env:DATABASE_URL = "sqlite:///:memory:"
$env:WORKER_LOOPS = "0"
$env:HEALTH_INCIDENT_POLLER_S = "0"
python -m pytest backend/tests/test_ads_connector_auth.py backend/tests/test_ads_connector_tools.py backend/tests/test_ads_connector_alerts.py -q
```

Tests cover OAuth/PKCE, callbacks, consent, token expiry/revocation/refresh
replay, grant boundaries, RPC schemas, modern/legacy discovery, preview/retry
handling, stale dashboard changes, preserved analyzer settings, atomic record
updates, alert CRUD, deduplication, recovery, currency/timezone and worker-only
scheduling. Provider services are mocked: these are not evidence of live Meta
writes, production AI completion, deployed OAuth acceptance or installation.
Also run `backend/tests/test_ads_connector_advanced.py` for the additional daily,
order, snapshot, cancellation and note-deletion interfaces. The SDK conformance
test uses the installed official Python MCP 2.x client over an in-process HTTP
transport and exercises actual discovery, tool listing and invocation.
