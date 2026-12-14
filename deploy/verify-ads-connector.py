"""Release acceptance, run inside the app container; never prints credentials.

Default uses an in-process HTTPS client. --live exercises the public HTTPS
origin. --with-meta also performs one real read of the default Meta account.
No ad, order, cost, rule or application-setting mutations are performed.
"""
import argparse
import base64
from datetime import datetime, timedelta
import hashlib
import json
import os
import re
import sys
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

# The verifier is bind-mounted under /tmp; application packages live at /app.
sys.path.insert(0, "/app")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--with-meta", action="store_true")
    args = parser.parse_args()
    from app.ads_connector import auth, storage
    from app import db
    assert db.engine.dialect.name == "postgresql", "Expected the production PostgreSQL database"
    storage._db()
    probe = "release-probe:" + str(uuid4())
    assert storage.create(probe, {"value": 1}, ttl=60)
    assert not storage.create(probe, {"value": 2}, ttl=60)
    assert storage.compare_update(probe, {"value": 1}, {"value": 3}, ttl=60)
    assert storage.take(probe) == {"value": 3}
    assert storage.take(probe) is None
    users = auth._admin_users()
    subject = next(email for email in users if auth.principal_for_subject(email))
    principal = auth.principal_for_subject(subject)
    origin = auth.public_url()
    if args.live:
        import requests
        client = requests.Session()
        def send(method, path, **kwargs):
            kwargs["allow_redirects"] = kwargs.pop("follow_redirects", True)
            return client.request(method, origin + path, timeout=180, **kwargs)
    else:
        from fastapi.testclient import TestClient
        from app.main import app
        client = TestClient(app, base_url=origin)
        def send(method, path, **kwargs):
            return client.request(method, path, **kwargs)
    report = {"mode": "public_https" if args.live else "staged_image", "database": "postgresql", "atomic_storage": True}
    callback = "https://chatgpt.com/connector_platform_oauth_redirect"
    verifier = "release-" + "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    client_id, tokens = None, {}
    try:
        assert send("GET", "/.well-known/oauth-protected-resource/ads-mcp").json()["resource"] == origin + "/ads-mcp"
        metadata = send("GET", "/.well-known/oauth-authorization-server").json()
        assert metadata["code_challenge_methods_supported"] == ["S256"]
        anonymous = send("POST", "/ads-mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"Accept": "application/json, text/event-stream"})
        assert anonymous.status_code == 401 and "WWW-Authenticate" in anonymous.headers
        registration = send("POST", auth.OAUTH_PATH + "/register", json={"redirect_uris": [callback], "client_name": "Ads Manager release acceptance"})
        assert registration.status_code == 201, f"OAuth registration failed: HTTP {registration.status_code}; {registration.text[:500]}"
        client_id = registration.json()["client_id"]
        consent = send("GET", auth.OAUTH_PATH + "/authorize", params={"client_id": client_id, "redirect_uri": callback,
            "response_type": "code", "code_challenge_method": "S256", "code_challenge": challenge,
            "resource": auth.resource_url(), "scope": " ".join(auth.SCOPES), "state": str(uuid4())})
        assert consent.status_code == 200
        assert "form-action 'self' " + callback + ";" in consent.headers["content-security-policy"]
        transaction = re.search(r'name="transaction" value="([^"]+)"', consent.text).group(1)
        approved = send("POST", auth.OAUTH_PATH + "/authorize", data={"transaction": transaction, "email": subject,
            "password": users[subject], "decision": "allow"}, follow_redirects=False)
        assert approved.status_code == 303
        query = parse_qs(urlsplit(approved.headers["location"]).query)
        assert query["iss"] == [origin] and "code" in query
        exchange = send("POST", auth.OAUTH_PATH + "/token", data={"grant_type": "authorization_code", "client_id": client_id,
            "code": query["code"][0], "redirect_uri": callback, "resource": auth.resource_url(), "code_verifier": verifier})
        assert exchange.status_code == 200
        tokens = exchange.json()
        def rpc(method, params=None, token=None):
            response = send("POST", "/ads-mcp", json={"jsonrpc": "2.0", "id": str(uuid4()), "method": method, "params": params or {}},
                headers={"Authorization": "Bearer " + (token or tokens["access_token"]), "Accept": "application/json, text/event-stream"})
            assert response.status_code == 200
            body = response.json()
            assert "error" not in body
            return body["result"]
        initialized = rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "release-acceptance", "version": "1"}})
        assert initialized["protocolVersion"] == "2025-11-25"
        listing = rpc("tools/list")
        assert len(listing["tools"]) >= 22
        capabilities = rpc("tools/call", {"name": "workspace_capabilities", "arguments": {}})
        assert capabilities["isError"] is False
        assert set(capabilities["structuredContent"]["stores"]) == set(principal.stores)
        denied = rpc("tools/call", {"name": "ads_overview", "arguments": {"store": "not_granted", "ad_account": "999",
            "start": "2026-11-01", "end": "2026-11-01"}})
        assert denied["isError"] is True
        report.update(oauth_pkce=True, oauth_scope_denial=True, mcp_initialize=True, tool_count=len(listing["tools"]),
            grants={store: len(accounts) for store, accounts in principal.stores.items()})
        if args.with_meta:
            store = "irrakids" if "irrakids" in principal.stores else next(iter(principal.stores))
            configured = db.get_app_setting(store, "meta_ad_account") or {}
            account = str(configured.get("id", "")).removeprefix("act_")
            if account not in principal.stores[store]:
                account = principal.stores[store][0]
            today = datetime.now(ZoneInfo("Africa/Casablanca")).date()
            overview = rpc("tools/call", {"name": "ads_overview", "arguments": {"store": store, "ad_account": account,
                "start": str(today - timedelta(days=1)), "end": str(today), "limit": 3}})
            report["live_meta_read"] = not overview.get("isError", False)
            if report["live_meta_read"]:
                data = overview["structuredContent"]
                report["meta_result"] = {"store": store, "campaigns_total": data.get("total"), "currency": data.get("currency")}
            else:
                report["meta_error"] = "Existing Meta connection could not return overview; inspect app connection status."
        refreshed = send("POST", auth.OAUTH_PATH + "/token", data={"grant_type": "refresh_token", "client_id": client_id,
            "refresh_token": tokens["refresh_token"], "resource": auth.resource_url()})
        assert refreshed.status_code == 200
        newer = refreshed.json()
        assert rpc("tools/call", {"name": "workspace_capabilities", "arguments": {}}, token=newer["access_token"])["isError"] is False
        revoked = send("POST", auth.OAUTH_PATH + "/revoke", data={"client_id": client_id, "token": newer["access_token"]})
        assert revoked.status_code == 200
        invalid = send("POST", "/ads-mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={"Authorization": "Bearer " + newer["access_token"], "Accept": "application/json, text/event-stream"})
        assert invalid.status_code == 401
        report["refresh_and_revocation"] = True
        print(json.dumps(report, indent=2), flush=True)
    finally:
        if client_id:
            storage.take("oauth:client:" + client_id)
        for name in ("access_token", "refresh_token"):
            for token in (tokens.get(name), locals().get("newer", {}).get(name)):
                if token:
                    storage.take(("oauth:access:" if name == "access_token" else "oauth:refresh:") + auth._digest(token))
        client.close()


if __name__ == "__main__":
    main()
