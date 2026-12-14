"""Application-wide authentication gate.

Until this module existed only a handful of routers checked a login (system
health, social agent, ad launcher, the confirmation team). Every other API â€”
Shopify stores, Meta ad accounts, profit costs, prompts, campaigns â€” answered
anonymously. This gate closes that without inventing a new user system; it only
enforces the logins the app already has:

* **Operator** â€” either credential set that already exists in the environment:
  ``PRODUCT_TESTING_USERNAME``/``PRODUCT_TESTING_PASSWORD`` (the shared login of
  the earlier whole-app gate, commit d12a904) or any ``SYSTEM_ADMIN_USERS``
  entry. Carried by the HttpOnly ``ptos_auth`` cookie, or by the existing
  system-admin bearer token (``Authorization``/``X-System-Admin-Token``) that the
  System Health, Social Agent and Ad Launcher pages already send.
* **Wholesale vendor** â€” ``/api/wholesale/login`` already verified the vendor
  password but issued nothing; it now also sets the ``ptos_vendor`` cookie. A
  vendor reaches only its own ``/api/wholesale/vendors/{id}/â€¦`` routes, the
  wholesale upload/analyze helpers and chat (as itself).

Routes that already carry their own verified credential pass straight through:
the confirmation team (per-handler tokens), the social-agent scheduler tick
(shared secret), the Shopify OAuth callback (signed state + Shopify HMAC).

Only API-shaped prefixes are gated. The static Next.js export, ``/uploads``
(Meta and Shopify fetch creatives from there by URL), ``/health`` and
``/legal`` stay public â€” none of them return data the API guards.

Kill switch: ``PTO_AUTH_GATE=off`` disables enforcement without a rebuild.
"""
from __future__ import annotations

from datetime import datetime

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

log = logging.getLogger("app.auth_gate")

OPERATOR_COOKIE = "ptos_auth"
VENDOR_COOKIE = "ptos_vendor"
CUSTOMER_COOKIE = "ptos_customer"
SELLER_CHAT_COOKIE = "ptos_seller_chat"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30
SHORT_COOKIE_MAX_AGE = 60 * 60 * 8

_FALSE = {"0", "false", "no", "off", "disabled"}

# ---------------------------------------------------------------------------
# Path policy
# ---------------------------------------------------------------------------

# Only these prefixes are ever gated. Everything else (the static export,
# /uploads, /health, /legal, /favicon.ico) is public by design.
GATED_PREFIXES = ("/api/", "/chatkit", "/proxy/", "/chat-media/")

# No credential needed: login endpoints, and the inert widget stale Shopify
# themes still request from storefronts.
PUBLIC_PATHS = frozenset({
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/session",
    "/api/system-health/login",
    "/api/system-health/me",          # answers {"error":"unauthorized"} itself
    "/api/confirmation/login",
    "/api/confirmation/admin/login",
    "/api/wholesale/login",
    "/api/page-builder/widget.js",
    # The credential is the delivery app's signed launch token in the body.
    "/api/sendo/session",
})

# Routes that verify their own credential inside the handler. Listed
# explicitly so a new route under a similar prefix is gated by default.
#   - Shopify OAuth callback: signed `state` + Shopify HMAC (main.py).
#   - Social-agent tick: X-Social-Agent-Key shared secret, or a system admin.
SELF_VERIFIED_PATHS = frozenset({
    "/api/shopify/oauth/callback",
    "/api/connections/meta/callback",
    "/api/social-agent/scheduler/tick",
    # Server-to-server from the delivery app, HMAC-signed with the launch secret.
    "/api/sendo/admin/connections",
    # The Sendo wholesale bridge delegates vendor credential checks to Sendo.
    "/api/wholesale/sendo/session",
    "/api/wholesale/sendo/session/logout",
    "/api/wholesale/sendo/products",
    "/api/wholesale/sendo/customers",
    "/api/wholesale/sendo/orders",
    # Seller login/application and handlers that verify seller bearer sessions.
    # Administrative affiliate routes remain behind the operator gate.
    "/api/affiliates/apply",
    "/api/affiliates/login",
    "/api/affiliates/logout",
    "/api/affiliates/me",
    "/api/affiliates/products",
    "/api/affiliates/orders",
    "/api/affiliates/dashboard",
    "/api/affiliates/payouts",
    "/api/affiliates/bank-accounts",
    "/api/affiliates/customers",
    "/api/affiliates/marks",
    "/api/affiliates/cities",
    "/api/affiliates/order-details",
    "/api/affiliates/order-cancellation",
})
# The confirmation team has its own agent/admin tokens, checked in every
# handler under this prefix; its members are not operators.
SELF_VERIFIED_PREFIXES = ("/api/confirmation/", "/api/customers/")

_SENDO_WHOLESALE_RECORD = re.compile(
    r"/api/wholesale/sendo/(?:products/[1-9][0-9]*|customers/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})"
)
_SENDO_WORKSPACE = re.compile(
    r"/api/wholesale/sendo/workspace/(?:products|orders|customers|upload-image|analyze-image|generate-image"
    r"|products/[1-9][0-9]*/variants/[1-9][0-9]*/inventory"
    r"|orders/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}/(?:payment|status|cancel)"
    r"|product-batches(?:/[0-9a-f]{32}/retry)?)"
)
_VENDOR_SCOPED = re.compile(r"^/api/wholesale/vendors/([^/]+)/")
VENDOR_SHARED_PATHS = frozenset({
    "/api/wholesale/upload-image",
    "/api/wholesale/analyze-image",
})
VENDOR_CHAT_PREFIXES = ("/api/chat/", "/chat-media/")
_CHAT_WS = re.compile(r"^/api/chat/ws/([^/]+)$")
_CHAT_ACCOUNT = re.compile(r"^/api/chat/account/[^/]+$")
# JSON-body chat writes: which field names the acting account.
_CHAT_BODY_IDENTITY = {
    "/api/chat/send": "sender",
    "/api/chat/read": "me",
    "/api/chat/register": "id",
}
_SCOPED_CHAT_PATHS = frozenset({
    "/api/chat/register", "/api/chat/search", "/api/chat/conversations", "/api/chat/messages",
    "/api/chat/send", "/api/chat/read", "/api/chat/upload",
})
_SENDO_CHAT_CATALOG_PATHS = frozenset({"/api/chat/sendo/catalog", "/api/chat/sendo/catalog/product"})

_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

# Sendo merchant workspaces (sendo_workspace.py) reach only these routes, and
# only for their own store. "where" says where the handler reads the store
# from: a handler reading `req.store` from a JSON body would act on the global
# (store=None) settings if the store rode only in the query string, so the
# store must be in the place the handler actually reads it. "services" lists
# which launched service may use the route, so True Profit alone does not
# open True Manager's routes. Each handler here was audited for env-credential
# fallbacks, store=None defaults and cross-store caches before being listed.
#
# Not listed on purpose: the AI analysis routes (/api/campaign/analyze*,
# /api/campaign/generate_action_tasks*, /api/ads-management/agent/*) spend the
# operator's model budget, and /api/shopify/stores is the operator registry.
_BOTH = ("true_profit", "true_manager")
_PROFIT = ("true_profit",)
_MANAGER = ("true_manager",)
WORKSPACE_ROUTES: tuple[tuple[str, re.Pattern, str, tuple[str, ...]], ...] = tuple(
    (method, re.compile(pattern), where, services)
    for method, pattern, where, services in (
        ("GET", r"^/api/sendo/me$", "query", _BOTH),
        ("POST", r"^/api/sendo/sync-stores$", "query", _BOTH),
        ("GET", r"^/api/connections/meta/status$", "query", _BOTH),
        ("POST", r"^/api/connections/meta/start$", "body", _BOTH),
        # Meta: read through the workspace's own connection (reporting_token).
        ("GET", r"^/api/meta/campaigns$", "query", _BOTH),
        ("GET", r"^/api/meta/ad_account$", "query", _BOTH),
        ("POST", r"^/api/meta/ad_account$", "body", _BOTH),
        ("GET", r"^/api/meta/ad_accounts$", "query", _BOTH),
        ("GET", r"^/api/meta/ad_account_timezone$", "query", _MANAGER),
        ("GET", r"^/api/meta/campaigns/[^/]+/adsets$", "query", _MANAGER),
        ("GET", r"^/api/meta/campaigns/[^/]+/adsets/orders$", "query", _MANAGER),
        ("GET", r"^/api/meta/campaigns/[^/]+/collection/orders$", "query", _MANAGER),
        ("GET", r"^/api/meta/campaigns/[^/]+/performance$", "query", _MANAGER),
        ("POST", r"^/api/meta/campaigns/[^/]+/status$", "body", _MANAGER),
        ("POST", r"^/api/meta/adsets/[^/]+/status$", "body", _MANAGER),
        # Per-store records in this app's database.
        ("GET", r"^/api/campaign_mappings$", "query", _BOTH),
        ("POST", r"^/api/campaign_mappings$", "body", _MANAGER),
        ("DELETE", r"^/api/campaign_mappings$", "query", _MANAGER),
        ("GET", r"^/api/campaign_meta$", "query", _MANAGER),
        ("GET", r"^/api/campaign_meta/[^/]+$", "query", _MANAGER),
        ("POST", r"^/api/campaign_meta$", "body", _MANAGER),
        ("POST", r"^/api/campaign_meta/timeline$", "body", _MANAGER),
        ("GET", r"^/api/campaign/analysis_checks/[^/]+$", "query", _MANAGER),
        ("POST", r"^/api/campaign/analysis_checks$", "body", _MANAGER),
        ("GET", r"^/api/campaign/action_tasks$", "query", _MANAGER),
        ("POST", r"^/api/campaign/action_tasks/save$", "body", _MANAGER),
        ("DELETE", r"^/api/campaign/action_tasks$", "query", _MANAGER),
        ("GET", r"^/api/exchange/usd_to_mad$", "query", _BOTH),
        ("POST", r"^/api/exchange/usd_to_mad$", "body", _BOTH),
        ("GET", r"^/api/profit_costs$", "query", _BOTH),
        ("POST", r"^/api/profit_costs$", "body", _BOTH),
        ("GET", r"^/api/profit_campaign_cards$", "query", _PROFIT),
        ("POST", r"^/api/profit_campaign_cards/calculate$", "body", _PROFIT),
        ("DELETE", r"^/api/profit_campaign_cards/[^/]+$", "query", _PROFIT),
        # Shopify: read through the workspace's synced store only.
        ("POST", r"^/api/shopify/products_brief$", "body", _BOTH),
        ("POST", r"^/api/shopify/product_variants_inventory$", "body", _MANAGER),
        ("POST", r"^/api/shopify/collection_products$", "body", _MANAGER),
        ("POST", r"^/api/shopify/orders_count_by_title$", "body", _MANAGER),
        ("POST", r"^/api/shopify/orders_count_paid_by_title$", "body", _MANAGER),
        ("POST", r"^/api/shopify/orders_delivery_rate_by_title$", "body", _MANAGER),
        ("POST", r"^/api/shopify/orders_count_total$", "body", _MANAGER),
        ("POST", r"^/api/shopify/orders_count_by_collection$", "body", _MANAGER),
        ("POST", r"^/api/ads-management/bundle$", "body", _MANAGER),
        ("POST", r"^/api/ads-management/shopify-hydrate$", "body", _MANAGER),
        ("POST", r"^/api/ads-management/product-delivery-issues$", "body", _MANAGER),
        ("POST", r"^/api/ads-management/utm-orders/warm$", "body", _MANAGER),
    )
)
WORKSPACE_HEADER = "x-workspace-token"
# Every parameter that names a store. meta_store picks whose Meta connection
# a handler reads, so it is pinned exactly like store and stores.
STORE_KEYS = ("store", "stores", "meta_store")


def workspace_route(method: str, path: str, service: str | None = None) -> Optional[str]:
    for allowed_method, pattern, where, services in WORKSPACE_ROUTES:
        if method == allowed_method and pattern.match(path) and (service is None or service in services):
            return where
    return None


def _store_values(raw: Any) -> list[str]:
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else str(raw).split(",")
    return [str(item).strip().lower() for item in items if str(item).strip()]


def gate_enabled() -> bool:
    return (os.getenv("PTO_AUTH_GATE") or "").strip().lower() not in _FALSE


def docs_enabled() -> bool:
    """/docs, /redoc and /openapi.json are off unless PTO_API_DOCS is truthy."""
    return (os.getenv("PTO_API_DOCS") or "").strip().lower() in {"1", "true", "yes", "on"}


def classify(path: str) -> str:
    """Return one of: public, self, vendor, chat, operator."""
    if not path.startswith(GATED_PREFIXES):
        return "public"
    if path in PUBLIC_PATHS:
        return "public"
    if path in SELF_VERIFIED_PATHS or path.startswith(SELF_VERIFIED_PREFIXES):
        return "self"
    if _SENDO_WHOLESALE_RECORD.fullmatch(path) or _SENDO_WORKSPACE.fullmatch(path):
        return "self"
    if _VENDOR_SCOPED.match(path) or path in VENDOR_SHARED_PATHS:
        return "vendor"
    if path.startswith(VENDOR_CHAT_PREFIXES):
        return "chat"
    return "operator"


# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------

_EPHEMERAL_SECRET = secrets.token_bytes(32)
_warned_secret = False


def _secret() -> bytes:
    global _warned_secret
    sec = (
        os.getenv("PRODUCT_TESTING_AUTH_SECRET")
        or os.getenv("SYSTEM_ADMIN_SECRET")
        or os.getenv("JWT_SECRET")
        or ""
    ).strip()
    if sec:
        return sec.encode("utf-8")
    # Never fall back to a constant that is readable in the public repo: a
    # per-process random secret only costs a re-login after a restart.
    if not _warned_secret:
        log.warning("auth gate: no PRODUCT_TESTING_AUTH_SECRET/SYSTEM_ADMIN_SECRET set; sessions end on restart")
        _warned_secret = True
    return _EPHEMERAL_SECRET


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(payload: dict) -> str:
    body = _b64e(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    sig = _b64e(hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def _unsign(token: str) -> Optional[dict]:
    try:
        tok = (token or "").strip()
        if not tok or "." not in tok:
            return None
        body, sig = tok.split(".", 1)
        expected = _b64e(hmac.new(_secret(), body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig):
            return None
        payload = json.loads(_b64d(body).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp") or 0) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:32]


# -- operator credentials ---------------------------------------------------

def _product_credentials() -> tuple[str, str]:
    return (
        (os.getenv("PRODUCT_TESTING_USERNAME") or "").strip(),
        (os.getenv("PRODUCT_TESTING_PASSWORD") or "").strip(),
    )


def _system_admins() -> list[dict]:
    from app.system_health_routes import _load_admin_users  # local: avoid import cycles
    try:
        return _load_admin_users()
    except Exception:
        return []


def check_operator_credentials(username: str, password: str) -> Optional[dict]:
    """Validate against every operator credential the environment defines.

    Returns {"sub", "name", "src", "fp"} on success. `fp` fingerprints the
    matched credential so changing that password revokes existing cookies.
    """
    user = (username or "").strip()
    pw = password or ""
    if not user or not pw:
        return None
    p_user, p_pw = _product_credentials()
    if p_user and p_pw:
        # Evaluate both comparisons so timing does not reveal which one failed.
        u_ok = hmac.compare_digest(user.lower().encode(), p_user.lower().encode())
        p_ok = hmac.compare_digest(pw.strip().encode(), p_pw.encode())
        if u_ok and p_ok:
            return {"sub": p_user, "name": None, "src": "product", "fp": _fingerprint("product", p_user, p_pw)}
    email = user.lower()
    for admin in _system_admins():
        if admin.get("email") == email and hmac.compare_digest(str(admin.get("password") or "").encode(), pw.encode()):
            return {"sub": email, "name": admin.get("name"), "src": "sys_admin",
                    "fp": _fingerprint("sys_admin", email, str(admin.get("password") or ""))}
    from app.operator_users import verify_credentials
    managed = verify_credentials(user, pw)
    if managed:
        username = managed["username"]
        return {"sub": username, "name": None, "src": "managed", "fp": _fingerprint("managed", username, managed["password_hash"])}
    return None


def _operator_fingerprint_valid(payload: dict) -> bool:
    src = payload.get("src")
    fp = payload.get("fp")
    if src == "product":
        p_user, p_pw = _product_credentials()
        return bool(p_user and p_pw) and hmac.compare_digest(str(fp), _fingerprint("product", p_user, p_pw))
    if src == "sys_admin":
        email = str(payload.get("sub") or "")
        for admin in _system_admins():
            if admin.get("email") == email:
                return hmac.compare_digest(str(fp), _fingerprint("sys_admin", email, str(admin.get("password") or "")))
    if src == "managed":
        from app.operator_users import get_user
        username = str(payload.get("sub") or "").lower()
        managed = get_user(username)
        return bool(managed) and hmac.compare_digest(str(fp), _fingerprint("managed", username, managed["password_hash"]))
    return False


def issue_operator_token(match: dict, ttl: int = COOKIE_MAX_AGE) -> str:
    now = int(time.time())
    return _sign({"k": "op", "sub": match["sub"], "name": match.get("name"), "src": match["src"],
                  "fp": match["fp"], "iat": now, "exp": now + ttl})


def verify_operator_token(token: str) -> Optional[dict]:
    payload = _unsign(token)
    if not payload or payload.get("k") != "op" or not _operator_fingerprint_valid(payload):
        return None
    return payload


def verify_system_admin_bearer(token: str) -> Optional[dict]:
    from app.system_health_routes import _verify_token  # the existing sys_admin token
    try:
        return _verify_token(token)
    except Exception:
        return None


# -- wholesale vendors ------------------------------------------------------

_vendor_resolver: Optional[Callable[[str], Any]] = None
_vendor_cache: dict[str, tuple[float, Optional[str]]] = {}
_vendor_cache_lock = threading.Lock()
_VENDOR_CACHE_TTL = 60.0


def set_vendor_resolver(fn: Callable[[str], Any]) -> None:
    """main.py registers how to load a vendor record ({... "password_hash"})."""
    global _vendor_resolver
    _vendor_resolver = fn


def invalidate_vendor_cache(vendor_id: str) -> None:
    with _vendor_cache_lock:
        _vendor_cache.pop((vendor_id or "").strip().lower(), None)


def _vendor_record(vendor_id: str) -> Optional[dict]:
    # Account lifetimes must be checked against current storage on every request.
    # A cached username could otherwise authenticate an earlier account after a
    # replacement with the same username/password, including on another worker.
    try:
        rec = _vendor_resolver(vendor_id) if _vendor_resolver else None
        return rec if isinstance(rec, dict) and rec.get("password_hash") else None
    except Exception:
        log.exception("auth gate: vendor lookup failed")
        return None


def _vendor_password_hash(vendor_id: str) -> Optional[str]:
    rec = _vendor_record(vendor_id)
    return str(rec["password_hash"]) if rec else None


def issue_vendor_token(vendor_id: str, password_hash: str, ttl: int = COOKIE_MAX_AGE,
                       *, account_id: str = "", chat_id: str = "") -> str:
    now = int(time.time())
    vid = (vendor_id or "").strip().lower()
    invalidate_vendor_cache(vid)
    secret = (password_hash or "") + ("\x1f" + account_id if account_id else "")
    return _sign({"k": "vendor", "sub": vid, "aid": account_id, "cid": chat_id or vid,
                  "fp": _fingerprint("vendor", vid, secret),
                  "iat": now, "exp": now + ttl})


def verify_vendor_token(token: str) -> Optional[dict]:
    payload = _unsign(token)
    if not payload or payload.get("k") != "vendor":
        return None
    vid = str(payload.get("sub") or "")
    rec = _vendor_record(vid)
    if not rec:
        return None
    account_id = str(rec.get("account_id") or "")
    chat_id = str(rec.get("chat_id") or vid).strip().lower()
    if str(payload.get("aid") or "") != account_id or str(payload.get("cid") or vid) != chat_id:
        return None
    current = str(rec["password_hash"]) + ("\x1f" + account_id if account_id else "")
    if not hmac.compare_digest(str(payload.get("fp")), _fingerprint("vendor", vid, current)):
        return None
    payload["chat_id"] = chat_id
    return payload


def issue_seller_chat_cookie(response: Response, request: Request, seller: dict) -> dict:
    """Exchange an already verified seller session for a chat-only cookie."""
    from app import db
    from app.affiliates import Seller, SellerSession
    from fastapi import HTTPException
    with db.SessionLocal() as session:
        row = session.get(Seller, str(seller.get("id") or ""))
        if row is None or row.status != "approved":
            raise HTTPException(403, "Approved seller sign in required")
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        session_hash = hashlib.sha256(bearer.encode()).hexdigest()
        source = session.get(SellerSession, session_hash)
        if not source or source.seller_id != row.id or source.expires_at <= datetime.utcnow():
            raise HTTPException(401, "Seller sign in required")
        now, ttl = int(time.time()), 7 * 86400
        chat_id = "seller:" + row.id
        token = _sign({"k": "seller_chat", "sub": row.id, "chat_id": chat_id, "sid": session_hash,
                       "fp": _fingerprint("seller_chat", row.id, row.password_hash),
                       "iat": now, "exp": now + ttl})
        set_session_cookie(response, request, SELLER_CHAT_COOKIE, token, ttl)
        return {"id": chat_id, "chat_id": chat_id, "name": row.name,
                "handle": row.username, "kind": "seller"}


def verify_seller_chat_token(token: str) -> Optional[dict]:
    payload = _unsign(token)
    if not payload or payload.get("k") != "seller_chat":
        return None
    from app import db
    from app.affiliates import Seller, SellerSession
    with db.SessionLocal() as session:
        row = session.get(Seller, str(payload.get("sub") or ""))
        if row is None or row.status != "approved":
            return None
        source = session.get(SellerSession, str(payload.get("sid") or ""))
        if not source or source.seller_id != row.id or source.expires_at <= datetime.utcnow():
            return None
        if not hmac.compare_digest(str(payload.get("fp") or ""), _fingerprint("seller_chat", row.id, row.password_hash)):
            return None
        payload["chat_id"] = "seller:" + row.id
        return payload


# ---------------------------------------------------------------------------
# Request inspection
# ---------------------------------------------------------------------------

def _headers(scope) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in scope.get("headers") or []:
        key = k.decode("latin-1").lower()
        val = v.decode("latin-1")
        out[key] = f"{out[key]}; {val}" if key == "cookie" and key in out else val
    return out


def _cookies(headers: dict[str, str]) -> dict[str, str]:
    jar: dict[str, str] = {}
    for part in (headers.get("cookie") or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            jar.setdefault(k.strip(), v.strip().strip('"'))
    return jar


def resolve_principals(headers: dict[str, str]) -> dict[str, Any]:
    """Every identity the request proves. Keys: operator, vendor, workspace, via_cookie."""
    out: dict[str, Any] = {"operator": None, "vendor": None, "customer": None, "seller_chat": None, "workspace": None, "via_cookie": False}
    ws_token = (headers.get(WORKSPACE_HEADER) or "").strip()
    if ws_token:
        from app.sendo_workspace import verify_session_token  # local: avoid import cycles
        out["workspace"] = verify_session_token(ws_token)
    auth = (headers.get("authorization") or "").strip()
    bearer = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
    for candidate in (bearer, (headers.get("x-system-admin-token") or "").strip()):
        if candidate:
            admin = verify_system_admin_bearer(candidate)
            if admin:
                out["operator"] = {"sub": admin.get("sub"), "name": admin.get("name"), "src": "sys_admin_bearer"}
                break
    jar = _cookies(headers)
    if not out["operator"] and jar.get(OPERATOR_COOKIE):
        op = verify_operator_token(jar[OPERATOR_COOKIE])
        if op:
            out["operator"] = op
            out["via_cookie"] = True
    vendor_tok = jar.get(VENDOR_COOKIE) or (headers.get("x-wholesale-token") or "").strip()
    if vendor_tok:
        vendor = verify_vendor_token(vendor_tok)
        if vendor:
            out["vendor"] = vendor
            if jar.get(VENDOR_COOKIE):
                out["via_cookie"] = True
    if jar.get(CUSTOMER_COOKIE):
        try:
            from app.customer_accounts import verify_session_token
            out["customer"] = verify_session_token(jar[CUSTOMER_COOKIE])
            if out["customer"]:
                out["via_cookie"] = True
        except ImportError:
            pass
    if jar.get(SELLER_CHAT_COOKIE):
        out["seller_chat"] = verify_seller_chat_token(jar[SELLER_CHAT_COOKIE])
        if out["seller_chat"]:
            out["via_cookie"] = True
    return out


def _origin_ok(headers: dict[str, str]) -> bool:
    """Cookie-authenticated writes must come from this site's own pages.

    SameSite=Lax already stops other sites; this also stops sibling
    *.chattbase.site hosts, which count as the same "site".
    """
    origin = (headers.get("origin") or "").strip()
    if not origin or origin == "null":
        return not origin  # absent is fine (non-browser client); literal "null" is not
    try:
        return urlsplit(origin).netloc.lower() == (headers.get("host") or "").lower()
    except Exception:
        return False


def _query(scope) -> dict[str, list[str]]:
    try:
        return parse_qs((scope.get("query_string") or b"").decode("latin-1"))
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# ASGI middleware
# ---------------------------------------------------------------------------

class AuthGateMiddleware:
    """Pure ASGI so it covers HTTP and WebSocket alike and never buffers streams."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        method = scope.get("method", "GET").upper() if scope["type"] == "http" else "WEBSOCKET"
        path = scope.get("path") or "/"
        kind = classify(path)
        # Approved Sendo media authenticates its short-lived image capability in the handler.
        if method == "GET" and re.fullmatch(r"/api/social-agent/sendo/media/[a-f0-9]{32}/[A-Za-z0-9_-]{43}\.jpg", path):
            kind = "self"
        headers = _headers(scope)
        sendo_chat = kind == "chat" and (
            headers.get("x-chat-provider") == "sendo" or _query(scope).get("provider") == ["sendo"]
        )
        if not gate_enabled() and not sendo_chat:
            return await self.app(scope, receive, send)
        # Customer routes validate their own role/session. Keep login and all
        # cookie-authenticated writes same-origin even before that dispatch.
        if path.startswith("/api/customers/") and method in _UNSAFE_METHODS and not _origin_ok(headers):
            return await self._deny(scope, receive, send, 403, "cross_origin_request_blocked")
        if method == "OPTIONS" or kind in ("public", "self"):
            return await self.app(scope, receive, send)

        # A browser can have independent native, Shopify, customer and operator
        # sessions. The Sendo inbox only accepts the explicit native identity.
        native_actor = None
        if sendo_chat:
            from app.sendo_wholesale_chat import read_chat_identity

            if (method in _UNSAFE_METHODS or method == "WEBSOCKET") and not _origin_ok(headers):
                return await self._deny(scope, receive, send, 403, "cross_origin_request_blocked")
            if not self._scoped_chat_path(path) and path not in _SENDO_CHAT_CATALOG_PATHS:
                return await self._deny(scope, receive, send, 403, "forbidden")
            try:
                native_actor = await read_chat_identity(headers)
            except HTTPException as exc:
                return await self._deny(scope, receive, send, exc.status_code, "sendo_chat_unavailable")

        who = resolve_principals(headers) if native_actor is None else {
            "operator": None, "vendor": None, "via_cookie": False,
        }
        operator, vendor = who["operator"], who["vendor"]

        if (method in _UNSAFE_METHODS or method == "WEBSOCKET") and who["via_cookie"] and not _origin_ok(headers):
            return await self._deny(scope, receive, send, 403, "cross_origin_request_blocked")

        if kind == "operator":
            if operator:
                return await self.app(scope, receive, send)
            if who["workspace"]:
                return await self._workspace(scope, receive, send, method, path, who["workspace"])
            return await self._deny(scope, receive, send, 401, "unauthorized")

        if operator:  # operators may act on any vendor and any chat account
            if kind == "chat":
                scope.setdefault("state", {})["chat_operator"] = True
            return await self.app(scope, receive, send)

        if kind == "vendor":
            if not vendor:
                return await self._deny(scope, receive, send, 401, "unauthorized")
            vid = str(vendor.get("sub") or "")
            m = _VENDOR_SCOPED.match(path)
            if m and m.group(1).strip().lower() != vid:
                return await self._deny(scope, receive, send, 403, "forbidden")
            return await self.app(scope, receive, send)

        # Each page supplies an actor hint; it must match a proven session.
        # This also handles a browser signed into merchant and customer roles.
        actors = [native_actor.chat_id] if native_actor is not None else []
        for principal in (who.get("customer"), who.get("seller_chat"), vendor):
            if principal:
                actors.append(str(principal.get("chat_id") or principal.get("sub") or "").strip().lower())
        actors = [actor for actor in actors if actor]
        if not actors:
            return await self._deny(scope, receive, send, 401, "unauthorized")
        claims = [v.strip().lower() for v in _query(scope).get("me", [])]
        if headers.get("x-chat-actor"):
            claims.append(headers["x-chat-actor"].strip().lower())
        m = _CHAT_WS.match(path)
        if m:
            claims.append(m.group(1).strip().lower())
        field = _CHAT_BODY_IDENTITY.get(path)
        if field and method == "POST":
            body, receive = await _buffer_body(receive)
            try:
                claimed = str((json.loads(body or b"{}") or {}).get(field) or "").strip().lower()
            except Exception:
                claimed = ""
            claims.append(claimed)
        if len(set(claims)) > 1 or claims and claims[0] not in actors:
            return await self._deny(scope, receive, send, 403, "forbidden")
        chat_id = claims[0] if claims else actors[0]
        state = scope.setdefault("state", {})
        state.update(chat_actor=chat_id, chat_actors=actors)
        if native_actor is not None:
            state["sendo_chat"] = native_actor
        elif chat_id.startswith(("customer:", "seller:")) and not self._scoped_chat_path(path):
            return await self._deny(scope, receive, send, 403, "forbidden")
        return await self.app(scope, receive, send)

    @staticmethod
    def _scoped_chat_path(path: str) -> bool:
        return (
            path in _SCOPED_CHAT_PATHS or bool(_CHAT_WS.fullmatch(path) or _CHAT_ACCOUNT.fullmatch(path))
            or path.startswith("/chat-media/")
        )

    async def _workspace(self, scope, receive, send, method: str, path: str, session: dict):
        """A Sendo merchant: allowed routes only, its own store only, no env credentials."""
        ws = str(session.get("sub") or "")
        where = workspace_route(method, path, str(session.get("svc") or ""))
        if not where:
            return await self._deny(scope, receive, send, 403, "forbidden")
        query = _query(scope)
        query_store = [v for key in STORE_KEYS for raw in query.get(key, []) for v in _store_values(raw)]
        body_store: list[str] = []
        if method in _UNSAFE_METHODS:
            body, receive = await _buffer_body(receive)
            if body.strip():
                try:
                    parsed = json.loads(body)
                except Exception:
                    return await self._deny(scope, receive, send, 403, "forbidden")
                if not isinstance(parsed, dict):
                    return await self._deny(scope, receive, send, 403, "forbidden")
                body_store = [v for key in STORE_KEYS for v in _store_values(parsed.get(key))]
        required = body_store if where == "body" else query_store
        if not required or any(v != ws for v in query_store + body_store):
            return await self._deny(scope, receive, send, 403, "forbidden")
        from app.tenant_context import workspace_scope  # local: avoid import cycles
        with workspace_scope(ws):
            return await self.app(scope, receive, send)

    @staticmethod
    async def _deny(scope, receive, send, status: int, error: str):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4401 if status == 401 else 4403})
            return
        body = json.dumps({"error": error, "detail": "Authentication required" if status == 401 else "Not allowed"}).encode()
        await send({"type": "http.response.start", "status": status, "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"),
        ]})
        await send({"type": "http.response.body", "body": body})


async def _buffer_body(receive, limit: int = 1_000_000):
    chunks: list[bytes] = []
    size = 0
    more = True
    while more:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > limit:
            break
        chunks.append(chunk)
        more = message.get("more_body", False)
    body = b"".join(chunks)
    sent = False

    async def replay():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return body, replay


# ---------------------------------------------------------------------------
# Login / session endpoints
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/api/auth", tags=["auth"])

_FAILS: dict[str, list[float]] = {}
_FAILS_LOCK = threading.Lock()
_FAIL_WINDOW = 15 * 60
_FAIL_LIMIT_PER_USER = 10
_FAIL_LIMIT_GLOBAL = 100


def _throttled(key: str) -> bool:
    cutoff = time.time() - _FAIL_WINDOW
    with _FAILS_LOCK:
        for k in (key, "*"):
            _FAILS[k] = [t for t in _FAILS.get(k, []) if t > cutoff]
        return len(_FAILS[key]) >= _FAIL_LIMIT_PER_USER or len(_FAILS["*"]) >= _FAIL_LIMIT_GLOBAL


def _record_failure(key: str) -> None:
    now = time.time()
    with _FAILS_LOCK:
        _FAILS.setdefault(key, []).append(now)
        _FAILS.setdefault("*", []).append(now)


def _secure_cookie(request: Request) -> bool:
    host = (request.headers.get("host") or "").split(":")[0].lower()
    return host not in {"localhost", "127.0.0.1", "testserver"}


def set_session_cookie(response: Response, request: Request, name: str, token: str, max_age: int) -> None:
    response.set_cookie(name, token, max_age=max_age, httponly=True, secure=_secure_cookie(request),
                        samesite="lax", path="/")


class LoginBody(BaseModel):
    username: Optional[str] = None
    email: Optional[str] = None
    password: str
    remember: Optional[bool] = True


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response):
    user = (body.username or body.email or "").strip()
    key = user.lower() or "?"
    if _throttled(key):
        response.status_code = 429
        return {"error": "too_many_attempts"}
    match = check_operator_credentials(user, body.password or "")
    if not match:
        _record_failure(key)
        response.status_code = 401
        return {"error": "invalid_credentials"}
    ttl = COOKIE_MAX_AGE if body.remember is not False else SHORT_COOKIE_MAX_AGE
    set_session_cookie(response, request, OPERATOR_COOKIE, issue_operator_token(match, ttl), ttl)
    data: dict[str, Any] = {"operator": {"name": match.get("name") or match["sub"], "sub": match["sub"]}}
    if match["src"] == "sys_admin":
        # The System Health / Social Agent / Ad Launcher pages keep their own
        # bearer token in localStorage; hand it over so they skip their login.
        from app.system_health_routes import _issue_token
        now = int(time.time())
        data["system_admin_token"] = _issue_token({"sub": match["sub"], "name": match.get("name"),
                                                   "role": "sys_admin", "iat": now, "exp": now + min(ttl, 7 * 24 * 3600)})
    return {"data": data}


@router.post("/logout")
async def logout(request: Request, response: Response):
    for name in (OPERATOR_COOKIE, VENDOR_COOKIE):
        response.delete_cookie(name, path="/", secure=_secure_cookie(request), httponly=True, samesite="lax")
    return {"data": {"ok": True}}


@router.get("/session")
async def session(request: Request):
    who = resolve_principals({k.lower(): v for k, v in request.headers.items()})
    op, vendor = who["operator"], who["vendor"]
    return {"data": {
        "gate": gate_enabled(),
        "operator": ({"sub": op.get("sub"), "name": op.get("name") or op.get("sub")} if op else None),
        "vendor": (vendor.get("sub") if vendor else None),
    }}


@router.post("/session")
async def upgrade_session(request: Request, response: Response):
    """Swap a still-valid system-admin bearer token for the operator cookie.

    Lets anyone already signed in to System Health keep working without a
    second login the first time the gate is switched on.
    """
    headers = {k.lower(): v for k, v in request.headers.items()}
    auth = (headers.get("authorization") or "").strip()
    token = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else ""
    admin = verify_system_admin_bearer(token) if token else None
    if not admin:
        response.status_code = 401
        return {"error": "unauthorized"}
    email = str(admin.get("sub") or "").lower()
    entry = next((a for a in _system_admins() if a.get("email") == email), None)
    if not entry:
        response.status_code = 401
        return {"error": "unauthorized"}
    match = {"sub": email, "name": entry.get("name"), "src": "sys_admin",
             "fp": _fingerprint("sys_admin", email, str(entry.get("password") or ""))}
    remaining = max(60, int(admin.get("exp") or 0) - int(time.time()))
    ttl = min(COOKIE_MAX_AGE, remaining)
    set_session_cookie(response, request, OPERATOR_COOKIE, issue_operator_token(match, ttl), ttl)
    return {"data": {"operator": {"sub": email, "name": entry.get("name") or email}}}
