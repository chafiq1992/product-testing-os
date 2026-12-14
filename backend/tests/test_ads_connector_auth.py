import base64
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.ads_connector import auth, storage


BASE = "https://pt.chattbase.site"
CALLBACK = "https://chatgpt.com/connector_platform_oauth_redirect"
EMAIL = "admin@example.test"
SCOPES = "ads:read ads:analyze ads:write ads:monitor"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")


@pytest.fixture
def client(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "connector.db"), connect_args={"check_same_thread": False})
    monkeypatch.setattr(storage, "_engine", lambda: engine)
    monkeypatch.setenv("ADS_CONNECTOR_ENABLED", "1")
    monkeypatch.setenv("ADS_CONNECTOR_PUBLIC_URL", BASE)
    monkeypatch.setenv("SYSTEM_ADMIN_USERS", json.dumps({EMAIL: "password-test-only"}))
    monkeypatch.setenv("ADS_CONNECTOR_GRANTS", json.dumps({EMAIL: {"stores": {"irrakids": ["act_123", "456"], "irranova": ["789"]}, "scopes": SCOPES.split()}}))
    monkeypatch.delenv("ADS_CONNECTOR_REDIRECT_URIS", raising=False)
    monkeypatch.delenv("ADS_CONNECTOR_ALLOWED_ORIGINS", raising=False)
    app = FastAPI()
    app.include_router(auth.router)

    @app.get("/protected")
    def protected(request: Request):
        principal = auth.authenticate(request, "ads:read")
        return {"subject": principal.subject, "stores": principal.stores, "scopes": sorted(principal.scopes)}

    with TestClient(app, base_url=BASE) as test_client:
        yield test_client
    engine.dispose()


def registered(client):
    response = client.post(auth.OAUTH_PATH + "/register", json={"redirect_uris": [CALLBACK]})
    assert response.status_code == 201, response.text
    return response.json()["client_id"]


def consent(client, client_id=None, **overrides):
    client_id = client_id or registered(client)
    params = {"client_id": client_id, "redirect_uri": CALLBACK, "response_type": "code", "code_challenge_method": "S256", "code_challenge": CHALLENGE, "resource": BASE + "/ads-mcp", "scope": SCOPES, "state": "state-test", **overrides}
    response = client.get(auth.OAUTH_PATH + "/authorize", params=params)
    assert response.status_code == 200, response.text
    transaction = re.search(r'name="transaction" value="([^"]+)"', response.text).group(1)
    return client_id, transaction


def code(client, client_id=None):
    client_id, transaction = consent(client, client_id)
    response = client.post(auth.OAUTH_PATH + "/authorize", data={"transaction": transaction, "email": EMAIL, "password": "password-test-only", "decision": "allow"}, follow_redirects=False)
    assert response.status_code == 303, response.text
    params = parse_qs(urlsplit(response.headers["location"]).query)
    assert params["iss"] == [BASE]
    assert params["state"] == ["state-test"]
    return client_id, params["code"][0]


def exchange(client, client_id, authorization_code, **changes):
    return client.post(auth.OAUTH_PATH + "/token", data={"grant_type": "authorization_code", "client_id": client_id, "code": authorization_code, "redirect_uri": CALLBACK, "resource": BASE + "/ads-mcp", "code_verifier": VERIFIER, **changes})


def connected(client):
    client_id, authorization_code = code(client)
    response = exchange(client, client_id, authorization_code)
    assert response.status_code == 200, response.text
    return client_id, response.json()


def test_discovery_and_feature_opt_in(client, monkeypatch):
    metadata = client.get("/.well-known/oauth-authorization-server").json()
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert metadata["authorization_response_iss_parameter_supported"] is True
    assert client.get("/.well-known/oauth-protected-resource/ads-mcp").json()["resource"] == BASE + "/ads-mcp"
    monkeypatch.setenv("ADS_CONNECTOR_ENABLED", "0")
    assert client.get("/.well-known/oauth-authorization-server").status_code == 404
    assert client.get("/protected").status_code == 404


def test_missing_token_produces_oauth_discovery_challenge(client):
    response = client.get("/protected")
    assert response.status_code == 401
    assert '/.well-known/oauth-protected-resource/ads-mcp"' in response.headers["www-authenticate"]


def test_consent_policy_allows_the_registered_callback_redirect_in_chrome(client):
    client_id = registered(client)
    response = client.get(auth.OAUTH_PATH + "/authorize", params={"client_id": client_id, "redirect_uri": CALLBACK,
        "response_type": "code", "code_challenge_method": "S256", "code_challenge": CHALLENGE,
        "resource": BASE + "/ads-mcp", "scope": SCOPES, "state": "chrome-callback-regression"})
    assert response.status_code == 200
    policy = response.headers["content-security-policy"]
    assert f"form-action 'self' {CALLBACK};" in policy
    assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
    assert "*" not in policy and "evil.example" not in policy
    assert response.headers["x-frame-options"] == "DENY"


def test_complete_pkce_flow_preserves_issuer_and_enforces_account_scope(client):
    _, tokens = connected(client)
    assert tokens["token_type"] == "Bearer"
    assert 3590 <= tokens["expires_in"] <= 3600
    response = client.get("/protected", headers={"Authorization": "Bearer " + tokens["access_token"]})
    assert response.status_code == 200
    assert response.json()["stores"] == {"irrakids": ["123", "456"], "irranova": ["789"]}
    principal = auth.principal_for_subject(EMAIL)
    assert principal.authorize("nouralibas", "act_123") == ("irrakids", "123")
    with pytest.raises(Exception) as exc:
        principal.authorize("irranova", "123")
    assert exc.value.status_code == 403


@pytest.mark.parametrize("redirect", ["https://evil.example/callback", "http://chatgpt.com/connector_platform_oauth_redirect", CALLBACK + "?next=evil", CALLBACK + "#fragment", "https://chatgpt.com.evil.example/connector_platform_oauth_redirect"])
def test_registration_rejects_nonallowlisted_callbacks(client, redirect):
    response = client.post(auth.OAUTH_PATH + "/register", json={"redirect_uris": [redirect]})
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_redirect_uri"


@pytest.mark.parametrize("changes,error", [({"code_challenge_method": "plain"}, "invalid_request"), ({"resource": "https://other.example/mcp"}, "invalid_target"), ({"scope": "ads:read admin"}, "invalid_scope"), ({"redirect_uri": "https://evil.example"}, "invalid_request")])
def test_authorization_rejects_untrusted_context(client, changes, error):
    client_id = registered(client)
    response = client.get(auth.OAUTH_PATH + "/authorize", params={"client_id": client_id, "redirect_uri": CALLBACK, "response_type": "code", "code_challenge_method": "S256", "code_challenge": CHALLENGE, "resource": BASE + "/ads-mcp", "state": "test", **changes})
    assert response.status_code == 400
    assert response.json()["error"] == error


def test_consent_cookie_and_one_use_transaction_prevent_csrf(client):
    _, transaction = consent(client)
    response = client.post(auth.OAUTH_PATH + "/authorize", data={"transaction": "wrong", "email": EMAIL, "password": "password-test-only", "decision": "allow"})
    assert response.status_code == 400
    response = client.post(auth.OAUTH_PATH + "/authorize", data={"transaction": transaction, "decision": "deny"}, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    response = client.post(auth.OAUTH_PATH + "/authorize", data={"transaction": transaction, "decision": "deny"}, follow_redirects=False)
    assert response.status_code == 303
    assert parse_qs(urlsplit(response.headers["location"]).query)["error"] == ["access_denied"]
    assert storage.get("oauth:consent:" + auth._digest(transaction)) is None


def test_bad_pkce_and_code_replay_fail(client):
    client_id, authorization_code = code(client)
    assert exchange(client, client_id, authorization_code, code_verifier="w" * 64).json()["error"] == "invalid_grant"
    assert exchange(client, client_id, authorization_code).json()["error"] == "invalid_grant"
    client_id, authorization_code = code(client, client_id)
    assert exchange(client, client_id, authorization_code).status_code == 200
    assert exchange(client, client_id, authorization_code).json()["error"] == "invalid_grant"


def test_token_cannot_cross_resource_or_client(client):
    client_id, authorization_code = code(client)
    other = registered(client)
    assert exchange(client, client_id, authorization_code, resource="https://other.example/mcp").json()["error"] == "invalid_target"
    assert exchange(client, other, authorization_code).json()["error"] == "invalid_grant"


def test_grant_reduction_and_admin_removal_apply_to_existing_tokens(client, monkeypatch):
    _, tokens = connected(client)
    headers = {"Authorization": "Bearer " + tokens["access_token"]}
    monkeypatch.setenv("ADS_CONNECTOR_GRANTS", json.dumps({EMAIL: {"stores": {"irrakids": ["123", "999"]}, "scopes": ["ads:read"]}}))
    response = client.get("/protected", headers=headers)
    assert response.status_code == 200
    assert response.json()["stores"] == {"irrakids": ["123"]}
    assert response.json()["scopes"] == ["ads:read"]
    monkeypatch.setenv("SYSTEM_ADMIN_USERS", "{}")
    assert client.get("/protected", headers=headers).status_code == 401
    assert auth.principal_for_subject(EMAIL) is None


def test_refresh_rotation_replay_revokes_session(client):
    client_id, tokens = connected(client)
    form = {"grant_type": "refresh_token", "client_id": client_id, "refresh_token": tokens["refresh_token"], "resource": BASE + "/ads-mcp"}
    response = client.post(auth.OAUTH_PATH + "/token", data=form)
    assert response.status_code == 200
    assert response.json()["refresh_token"] != tokens["refresh_token"]
    new_headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    assert client.get("/protected", headers=new_headers).status_code == 200
    assert client.post(auth.OAUTH_PATH + "/token", data=form).json()["error"] == "invalid_grant"
    assert client.get("/protected", headers=new_headers).status_code == 401


def test_revocation_invalidates_access_and_refresh(client):
    client_id, tokens = connected(client)
    response = client.post(auth.OAUTH_PATH + "/revoke", data={"client_id": client_id, "token": tokens["access_token"]})
    assert response.status_code == 200
    assert client.get("/protected", headers={"Authorization": "Bearer " + tokens["access_token"]}).status_code == 401
    response = client.post(auth.OAUTH_PATH + "/token", data={"grant_type": "refresh_token", "client_id": client_id, "refresh_token": tokens["refresh_token"], "resource": BASE + "/ads-mcp"})
    assert response.json()["error"] == "invalid_grant"


def test_untrusted_browser_origin_is_rejected(client):
    _, tokens = connected(client)
    response = client.get("/protected", headers={"Authorization": "Bearer " + tokens["access_token"], "Origin": "https://evil.example"})
    assert response.status_code == 403


def test_credentials_stay_on_sign_in_page_and_tokens_are_hashed_at_rest(client):
    client_id, transaction = consent(client)
    response = client.post(auth.OAUTH_PATH + "/authorize", data={"transaction": transaction, "email": EMAIL, "password": "wrong-password", "decision": "allow"}, follow_redirects=False)
    assert parse_qs(urlsplit(response.headers["location"]).query)["error"] == ["access_denied"]
    assert "wrong-password" not in response.headers["location"]
    _, tokens = connected(client)
    saved = json.dumps(storage.list_prefix("oauth:", 1000))
    assert tokens["access_token"] not in saved
    assert tokens["refresh_token"] not in saved
    assert "password-test-only" not in saved


def test_expired_codes_and_access_tokens_are_rejected(client):
    client_id, authorization_code = code(client)
    key = "oauth:code:" + auth._digest(authorization_code)
    storage.put(key, storage.get(key), -1)
    assert exchange(client, client_id, authorization_code).json()["error"] == "invalid_grant"
    _, tokens = connected(client)
    key = "oauth:access:" + auth._digest(tokens["access_token"])
    storage.put(key, storage.get(key), -1)
    assert client.get("/protected", headers={"Authorization": "Bearer " + tokens["access_token"]}).status_code == 401


def test_token_never_gains_scopes_beyond_original_consent(client):
    client_id, transaction = consent(client, scope="ads:read")
    response = client.post(auth.OAUTH_PATH + "/authorize", data={"transaction": transaction, "email": EMAIL, "password": "password-test-only", "decision": "allow"}, follow_redirects=False)
    authorization_code = parse_qs(urlsplit(response.headers["location"]).query)["code"][0]
    tokens = exchange(client, client_id, authorization_code).json()
    assert tokens["scope"] == "ads:read"
    response = client.get("/protected", headers={"Authorization": "Bearer " + tokens["access_token"]})
    assert response.json()["scopes"] == ["ads:read"]


def test_storage_claim_and_take_are_atomic_across_threads(client):
    storage.get("warmup")
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda _: storage.create("one-use", {"code": "same"}, 60), range(16)))
        taken = list(pool.map(lambda _: storage.take("one-use"), range(16)))
    assert sum(claims) == 1
    assert taken.count({"code": "same"}) == 1


def test_storage_cas_lease_expiration_and_prefix_is_literal(client):
    assert storage.create("lock", {"owner": "old"}, -1)
    assert storage.create("lock", {"owner": "new"}, 60)
    assert not storage.compare_update("lock", {"owner": "old"}, {"owner": "wrong"}, 60)
    assert not storage.delete_if("lock", {"owner": "old"})
    assert storage.compare_update("lock", {"owner": "new"}, {"owner": "done"}, 60)
    assert storage.delete_if("lock", {"owner": "done"})
    storage.put("literal_%:one", {"a": 1})
    storage.put("literal_AB:two", {"a": 2})
    assert storage.list_prefix("literal_%:") == [("literal_%:one", {"a": 1})]
