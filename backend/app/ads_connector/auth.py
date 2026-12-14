"""OAuth authorization-code + S256 PKCE for the private Ads Manager connector.

This is independent of the dashboard's legacy bearer format. Only opaque,
short-lived tokens are accepted; grants and administrator status are checked
again on every request. Browser credentials never become tool arguments.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from . import storage
from .integration import register_self_verified_paths

register_self_verified_paths()


router = APIRouter(tags=["ads-connector-oauth"])
SCOPES = ("ads:read", "ads:analyze", "ads:write", "ads:monitor")
OAUTH_PATH = "/api/ads-connector/oauth"
ACCESS_TTL = 3600
SESSION_TTL = 30 * 24 * 3600
CONSENT_TTL = 600
CODE_TTL = 120
COOKIE = "ads_connector_consent"
_NO_CACHE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def enabled() -> bool:
    return os.getenv("ADS_CONNECTOR_ENABLED", "").strip().lower() in {"1", "true", "yes"}


def ensure_enabled() -> None:
    if not enabled():
        raise HTTPException(404, "Ads connector is disabled")


def public_url() -> str:
    value = os.getenv("ADS_CONNECTOR_PUBLIC_URL", "https://pt.chattbase.site").strip().rstrip("/")
    parsed = urlsplit(value)
    local = os.getenv("ADS_CONNECTOR_ALLOW_LOOPBACK", "") == "1" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (parsed.scheme != "https" and not (local and parsed.scheme == "http")) or not parsed.netloc or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
        raise HTTPException(503, "ADS_CONNECTOR_PUBLIC_URL must be an HTTPS origin")
    return value


def resource_url() -> str:
    return public_url() + "/ads-mcp"


def challenge(scope: str | None = None, error: str = "invalid_token") -> str:
    result = f'Bearer resource_metadata="{public_url()}/.well-known/oauth-protected-resource/ads-mcp", error="{error}", error_description="Sign in to Ads Manager to continue"'
    if scope:
        result += f', scope="{scope}"'
    return result


def unauthorized(scope: str | None = None) -> HTTPException:
    return HTTPException(401, "Ads Manager authentication required", headers={"WWW-Authenticate": challenge(scope), **_NO_CACHE})


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _admin_users() -> dict[str, str]:
    try:
        value = json.loads(os.getenv("SYSTEM_ADMIN_USERS", "{}"))
    except (ValueError, TypeError):
        return {}
    if isinstance(value, dict):
        return {str(email).strip().lower(): str(password) for email, password in value.items() if email and password}
    if isinstance(value, list):
        return {str(user["email"]).strip().lower(): str(user["password"]) for user in value if isinstance(user, dict) and user.get("email") and user.get("password")}
    return {}


def _grant(subject: str) -> dict[str, Any] | None:
    try:
        values = json.loads(os.getenv("ADS_CONNECTOR_GRANTS", "{}"))
        grant = values.get(subject)
        if not isinstance(grant, dict):
            return None
        stores: dict[str, tuple[str, ...]] = {}
        for name, accounts in grant.get("stores", {}).items():
            canonical = str(name).strip().lower()
            if canonical == "nouralibas":
                canonical = "irrakids"
            if not re.fullmatch(r"[a-z0-9_-]{1,64}", canonical) or not isinstance(accounts, list):
                continue
            normalized = tuple(sorted({str(account).removeprefix("act_") for account in accounts if re.fullmatch(r"(?:act_)?[0-9]{1,32}", str(account))}))
            if normalized:
                stores[canonical] = normalized
        scopes = tuple(scope for scope in SCOPES if scope in grant.get("scopes", []))
        return {"stores": stores, "scopes": scopes} if stores and scopes else None
    except (ValueError, TypeError, AttributeError):
        return None


@dataclass(frozen=True)
class Principal:
    subject: str
    stores: dict[str, tuple[str, ...]]
    scopes: frozenset[str]
    token_id: str

    def require(self, scope: str) -> None:
        if scope not in self.scopes:
            raise HTTPException(403, f"Missing scope: {scope}", headers={"WWW-Authenticate": challenge(scope, "insufficient_scope")})

    def authorize(self, store: str, ad_account: str) -> tuple[str, str]:
        canonical = str(store).strip().lower()
        if canonical == "nouralibas":
            canonical = "irrakids"
        account = str(ad_account).removeprefix("act_")
        if account not in self.stores.get(canonical, ()):
            raise HTTPException(403, "Store or ad account is outside the connector grant")
        return canonical, account


def principal_for_subject(subject: str) -> Principal | None:
    """Resolve current scheduler access; never exposes or fabricates a token."""
    if not enabled() or subject not in _admin_users():
        return None
    grant = _grant(subject)
    if not grant:
        return None
    return Principal(subject, grant["stores"], frozenset(grant["scopes"]), "scheduler")


def _current_session(session: dict[str, Any] | None) -> tuple[dict[str, tuple[str, ...]], frozenset[str]] | None:
    if not isinstance(session, dict) or session.get("resource") != resource_url() or session.get("expires_at", 0) <= time.time():
        return None
    subject = session.get("subject", "")
    if subject not in _admin_users():
        return None
    grant = _grant(subject)
    if not grant:
        return None
    stores = {name: tuple(account for account in accounts if account in grant["stores"].get(name, ())) for name, accounts in session.get("stores", {}).items()}
    stores = {name: accounts for name, accounts in stores.items() if accounts}
    scopes = frozenset(session.get("scopes", ())).intersection(grant["scopes"])
    return (stores, scopes) if stores and scopes else None


def authenticate(request: Request, required_scope: str | None = None) -> Principal:
    ensure_enabled()
    check_origin(request)
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise unauthorized(required_scope)
    token = header[7:].strip()
    if not token or len(token) > 512:
        raise unauthorized(required_scope)
    token_id = _digest(token)
    access = storage.get("oauth:access:" + token_id)
    if not isinstance(access, dict):
        raise unauthorized(required_scope)
    session = storage.get("oauth:session:" + str(access.get("session_id", "")))
    current = _current_session(session)
    if not current or access.get("expires_at", 0) <= time.time():
        raise unauthorized(required_scope)
    principal = Principal(session["subject"], current[0], current[1], token_id)
    if required_scope:
        principal.require(required_scope)
    return principal


def check_origin(request: Request) -> None:
    """Reject untrusted browser origins; server-to-server callers omit Origin."""
    origin = request.headers.get("origin")
    if not origin:
        return
    allowed = {public_url(), "https://chatgpt.com", "https://chat.openai.com"}
    allowed.update(value.strip().rstrip("/") for value in os.getenv("ADS_CONNECTOR_ALLOWED_ORIGINS", "").split(",") if value.strip())
    if origin.rstrip("/") not in allowed:
        raise HTTPException(403, "Origin is not permitted")


def _error(error: str, detail: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": detail}, status_code=status, headers=_NO_CACHE)


def _rate(request: Request, group: str, limit: int, seconds: int) -> None:
    identity = request.client.host if request.client else "unknown"
    bucket = int(time.time()) // seconds
    key = f"oauth:rate:{group}:{_digest(identity)}:{bucket}"
    for _ in range(20):
        count = storage.get(key)
        if count is None:
            if storage.create(key, 1, seconds * 2):
                return
        elif count >= limit:
            raise HTTPException(429, "Too many OAuth attempts; try again later", headers={"Retry-After": str(seconds)})
        elif storage.compare_update(key, count, count + 1, seconds * 2):
            return
    raise HTTPException(429, "OAuth rate limit busy; try again later")


def _redirect_allowlist() -> set[str]:
    try:
        values = json.loads(os.getenv("ADS_CONNECTOR_REDIRECT_URIS", '["https://chatgpt.com/connector_platform_oauth_redirect"]'))
        return set(values) if isinstance(values, list) and all(isinstance(value, str) for value in values) else set()
    except ValueError:
        return set()


def _valid_redirect(uri: str) -> bool:
    parsed = urlsplit(uri)
    local = os.getenv("ADS_CONNECTOR_ALLOW_LOOPBACK", "") == "1" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    return bool(uri in _redirect_allowlist() and (parsed.scheme == "https" or (local and parsed.scheme == "http")) and parsed.netloc and not parsed.username and not parsed.password and not parsed.fragment)


@router.get("/.well-known/oauth-authorization-server")
def authorization_metadata():
    ensure_enabled()
    base = public_url()
    return {"issuer": base, "authorization_endpoint": base + OAUTH_PATH + "/authorize", "token_endpoint": base + OAUTH_PATH + "/token", "registration_endpoint": base + OAUTH_PATH + "/register", "revocation_endpoint": base + OAUTH_PATH + "/revoke", "response_types_supported": ["code"], "grant_types_supported": ["authorization_code", "refresh_token"], "token_endpoint_auth_methods_supported": ["none"], "code_challenge_methods_supported": ["S256"], "scopes_supported": list(SCOPES), "authorization_response_iss_parameter_supported": True}


@router.get("/.well-known/oauth-protected-resource/ads-mcp")
def protected_metadata():
    ensure_enabled()
    return {"resource": resource_url(), "authorization_servers": [public_url()], "bearer_methods_supported": ["header"], "scopes_supported": list(SCOPES), "resource_name": "Ads Manager"}


class ClientRegistration(BaseModel):
    model_config = ConfigDict(extra="ignore")
    redirect_uris: list[str] = Field(min_length=1, max_length=5)
    client_name: str = Field(default="ChatGPT Ads Manager", max_length=120)
    token_endpoint_auth_method: str = "none"
    grant_types: list[str] = Field(default_factory=lambda: ["authorization_code", "refresh_token"])
    response_types: list[str] = Field(default_factory=lambda: ["code"])


@router.post(OAUTH_PATH + "/register")
def register(request: Request, body: ClientRegistration):
    ensure_enabled()
    check_origin(request)
    _rate(request, "register", 60, 3600)
    if body.token_endpoint_auth_method != "none" or body.response_types != ["code"] or not set(body.grant_types).issubset({"authorization_code", "refresh_token"}) or "authorization_code" not in body.grant_types:
        return _error("invalid_client_metadata", "Only public PKCE authorization-code clients are supported")
    if any(not _valid_redirect(uri) for uri in body.redirect_uris):
        return _error("invalid_redirect_uri", "Every redirect URI must exactly match ADS_CONNECTOR_REDIRECT_URIS")
    client_id = "ads_" + secrets.token_urlsafe(24)
    client = {**body.model_dump(), "client_id": client_id, "client_id_issued_at": int(time.time())}
    storage.create("oauth:client:" + client_id, client)
    return JSONResponse(client, status_code=201, headers=_NO_CACHE)


def _authorize_query(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    query = request.query_params
    client = storage.get("oauth:client:" + str(query.get("client_id", "")))
    redirect = query.get("redirect_uri", "")
    if not isinstance(client, dict) or redirect not in client.get("redirect_uris", []) or not _valid_redirect(redirect):
        return None, _error("invalid_request", "Unknown client or redirect URI")
    if query.get("response_type") != "code" or query.get("code_challenge_method") != "S256" or not re.fullmatch(r"[A-Za-z0-9_-]{43}", query.get("code_challenge", "")):
        return None, _error("invalid_request", "Authorization code with S256 PKCE is required")
    if query.get("resource") != resource_url():
        return None, _error("invalid_target", "The resource must equal the Ads Manager MCP URL")
    scopes = query.get("scope", "ads:read").split()
    if not scopes or not set(scopes).issubset(SCOPES):
        return None, _error("invalid_scope", "Unsupported Ads Manager scope")
    state = query.get("state", "")
    if not state or len(state) > 2048:
        return None, _error("invalid_request", "A bounded OAuth state value is required")
    return {"client_id": client["client_id"], "client_name": client["client_name"], "redirect_uri": redirect, "resource": resource_url(), "scopes": sorted(set(scopes)), "state": state, "challenge": query["code_challenge"]}, None


def _consent_page(txn: str, pending: dict[str, Any]) -> str:
    esc = html.escape
    scopes = ", ".join(pending["scopes"])
    return f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Connect Ads Manager</title><body style="font:16px system-ui;max-width:600px;margin:48px auto;padding:24px"><h1>Connect Ads Manager</h1><p><strong>{esc(pending['client_name'])}</strong> requests: {esc(scopes)}.</p><p>Sign in with your Ads Manager system administrator account. Access is limited to your configured stores and ad accounts. Write access allows requested advertising changes; analysis may use the app's AI services.</p><form method="post" action="{OAUTH_PATH}/authorize"><input type="hidden" name="transaction" value="{esc(txn)}"><label>Email <input name="email" type="email" autocomplete="username" required maxlength="254"></label><p><label>Password <input name="password" type="password" autocomplete="current-password" required maxlength="1024"></label></p><button name="decision" value="allow" type="submit">Sign in and allow</button> <button name="decision" value="deny" type="submit" formnovalidate>Cancel</button></form></body></html>'''


@router.get(OAUTH_PATH + "/authorize")
def authorize(request: Request):
    ensure_enabled()
    pending, error = _authorize_query(request)
    if error:
        return error
    txn = secrets.token_urlsafe(32)
    storage.create("oauth:consent:" + _digest(txn), pending, CONSENT_TTL)
    # Chrome also applies form-action to the POST's cross-origin 303 redirect.
    # Permit only the callback already validated against the exact allowlist.
    callback = urlsplit(pending["redirect_uri"])
    callback_source = urlunsplit((callback.scheme, callback.netloc, callback.path, "", ""))
    policy = f"default-src 'none'; style-src 'unsafe-inline'; form-action 'self' {callback_source}; base-uri 'none'; frame-ancestors 'none'"
    response = HTMLResponse(_consent_page(txn, pending), headers={**_NO_CACHE, "Content-Security-Policy": policy, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"})
    response.set_cookie(COOKIE, txn, max_age=CONSENT_TTL, httponly=True, secure=urlsplit(public_url()).scheme == "https", samesite="lax", path=OAUTH_PATH + "/authorize")
    return response


def _callback(pending: dict[str, Any], **params: str) -> RedirectResponse:
    split = urlsplit(pending["redirect_uri"])
    query = split.query + ("&" if split.query else "") + urlencode({**params, "state": pending["state"], "iss": public_url()})
    response = RedirectResponse(urlunsplit((split.scheme, split.netloc, split.path, query, "")), status_code=303, headers=_NO_CACHE)
    response.delete_cookie(COOKIE, path=OAUTH_PATH + "/authorize")
    return response


@router.post(OAUTH_PATH + "/authorize")
async def authorize_submit(request: Request):
    ensure_enabled()
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") != public_url():
        raise HTTPException(403, "Authorization form origin is invalid")
    if len(await request.body()) > 8192:
        return _error("invalid_request", "Authorization form is too large")
    form = await request.form()
    txn = str(form.get("transaction", ""))
    cookie = request.cookies.get(COOKIE, "")
    if not txn or not cookie or not hmac.compare_digest(txn, cookie):
        return _error("invalid_request", "Authorization session is invalid; start again")
    _rate(request, "login", 20, 300)
    pending = storage.take("oauth:consent:" + _digest(txn))
    if not isinstance(pending, dict):
        return _error("invalid_request", "Authorization session has expired; start again")
    if form.get("decision") != "allow":
        return _callback(pending, error="access_denied", error_description="The administrator declined access")
    subject = str(form.get("email", "")).strip().lower()
    password = str(form.get("password", ""))
    expected = _admin_users().get(subject)
    if not expected or not hmac.compare_digest(expected.encode(), password.encode()):
        return _callback(pending, error="access_denied", error_description="Administrator sign-in failed")
    grant = _grant(subject)
    if not grant or not set(pending["scopes"]).issubset(grant["scopes"]):
        return _callback(pending, error="access_denied", error_description="This account lacks the requested connector grant")
    code = secrets.token_urlsafe(32)
    storage.create("oauth:code:" + _digest(code), {**pending, "subject": subject, "stores": grant["stores"]}, CODE_TTL)
    return _callback(pending, code=code)


def _issue_tokens(session_id: str, session: dict[str, Any]) -> dict[str, Any]:
    remaining = max(1, session["expires_at"] - time.time())
    ttl = min(ACCESS_TTL, remaining)
    access = secrets.token_urlsafe(40)
    refresh = secrets.token_urlsafe(40)
    storage.create("oauth:access:" + _digest(access), {"session_id": session_id, "expires_at": time.time() + ttl}, ttl)
    storage.create("oauth:refresh:" + _digest(refresh), {"session_id": session_id, "client_id": session["client_id"], "used": False}, remaining)
    current = _current_session(session)
    scopes = sorted(current[1]) if current else []
    return {"access_token": access, "token_type": "Bearer", "expires_in": int(ttl), "refresh_token": refresh, "scope": " ".join(scopes)}


@router.post(OAUTH_PATH + "/token")
async def token(request: Request):
    ensure_enabled()
    check_origin(request)
    _rate(request, "token", 120, 60)
    if len(await request.body()) > 8192:
        return _error("invalid_request", "Token request is too large")
    form = await request.form()
    client_id = str(form.get("client_id", ""))
    client = storage.get("oauth:client:" + client_id)
    if not client:
        return _error("invalid_client", "Unknown OAuth client")
    if form.get("resource") != resource_url():
        return _error("invalid_target", "The resource must equal the Ads Manager MCP URL")
    grant_type = form.get("grant_type")
    if grant_type == "authorization_code":
        code = str(form.get("code", ""))
        pending = storage.take("oauth:code:" + _digest(code))
        verifier = str(form.get("code_verifier", ""))
        calculated = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        if not isinstance(pending, dict) or pending.get("client_id") != client_id or pending.get("redirect_uri") != form.get("redirect_uri") or pending.get("resource") != resource_url() or not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier) or not hmac.compare_digest(pending.get("challenge", ""), calculated):
            return _error("invalid_grant", "Authorization code or PKCE verifier is invalid")
        session_id = secrets.token_urlsafe(24)
        session = {"subject": pending["subject"], "client_id": client_id, "resource": resource_url(), "scopes": pending["scopes"], "stores": pending["stores"], "expires_at": time.time() + SESSION_TTL}
        if not _current_session(session):
            return _error("invalid_grant", "The administrator grant is no longer valid")
        storage.create("oauth:session:" + session_id, session, SESSION_TTL)
    elif grant_type == "refresh_token" and "refresh_token" in client.get("grant_types", []):
        key = "oauth:refresh:" + _digest(str(form.get("refresh_token", "")))
        refresh = storage.get(key)
        if not isinstance(refresh, dict) or refresh.get("client_id") != client_id:
            return _error("invalid_grant", "Refresh token is invalid or already used")
        session_id = refresh["session_id"]
        session = storage.get("oauth:session:" + session_id)
        if not _current_session(session):
            return _error("invalid_grant", "The administrator session is no longer valid")
        # Retain an atomically marked credential until its session expires.
        # A delete followed by a replay marker would leave a cross-worker gap.
        if refresh.get("used") or not storage.compare_update(key, refresh, {**refresh, "used": True}, max(1, session["expires_at"] - time.time())):
            storage.take("oauth:session:" + session_id)
            return _error("invalid_grant", "Refresh token is already used; the session was revoked")
    else:
        return _error("unsupported_grant_type", "Unsupported OAuth grant type")
    return JSONResponse(_issue_tokens(session_id, session), headers=_NO_CACHE)


@router.post(OAUTH_PATH + "/revoke")
async def revoke(request: Request):
    ensure_enabled()
    check_origin(request)
    if len(await request.body()) > 8192:
        return _error("invalid_request", "Revocation request is too large")
    form = await request.form()
    token_value = str(form.get("token", ""))
    client_id = str(form.get("client_id", ""))
    for prefix in ("oauth:access:", "oauth:refresh:"):
        key = prefix + _digest(token_value)
        record = storage.get(key)
        if isinstance(record, dict):
            session_key = "oauth:session:" + str(record.get("session_id", ""))
            session = storage.get(session_key)
            if isinstance(session, dict) and session.get("client_id") == client_id:
                storage.take(session_key)
                storage.take(key)
    return JSONResponse({}, headers=_NO_CACHE)
