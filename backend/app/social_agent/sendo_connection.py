"""Admin-authorized, store-scoped Instagram connection for Sendo."""

import json
import os
import re
import secrets
import time
from urllib.parse import urlencode

import requests
from cryptography.fernet import Fernet
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from starlette.responses import RedirectResponse

from app import db, meta_connection as oauth
from app.system_health_routes import _get_admin


router = APIRouter(prefix="/sendo")
STORE = "sendo"
INSTAGRAM_USERNAME = "sendolivraison"
INSTAGRAM_ID = "17841426624147544"
GRANT = "sendo_instagram_grant"
PENDING = "sendo_instagram_connect_state"
SCOPES = ("pages_show_list", "pages_read_engagement", "instagram_basic", "instagram_content_publish")


class ConnectBody(BaseModel):
    username: str


class AccountMismatch(ValueError):
    pass


def _username(value: str) -> str:
    name = str(value or "").strip().removeprefix("@").lower()
    if not re.fullmatch(r"[a-z0-9._]{1,30}", name):
        raise AccountMismatch("Enter the exact Instagram username for Sendo.")
    return name


def _check_destination(page_id: str, instagram_id: str, username: str = ""):
    if not page_id.isdigit() or not instagram_id.isdigit():
        raise AccountMismatch("The selected Page needs a linked Instagram professional account.")
    if instagram_id != INSTAGRAM_ID:
        raise AccountMismatch("The linked Instagram account is different from Sendo’s verified account.")
    for key, value in os.environ.items():
        if key.endswith("_SENDO"):
            continue
        if (re.fullmatch(r"META_PAGE_ID(?:_[A-Z0-9_]+)?", key) and value == page_id
                or re.fullmatch(r"META_INSTAGRAM_ACCOUNT_ID(?:_[A-Z0-9_]+)?", key) and value == instagram_id):
            raise AccountMismatch("This destination belongs to another configured store.")
    if username and username.lower() != INSTAGRAM_USERNAME:
        raise AccountMismatch("Connect the verified Sendo Instagram account @sendolivraison.")


def _cipher() -> Fernet:
    return Fernet(os.environ["CONNECTION_ENCRYPTION_KEY"].strip().encode())


def credentials() -> dict:
    record = db.get_app_setting(STORE, GRANT) or {}
    page_token = True
    if record:
        if record.get("expires_at") and record["expires_at"] <= time.time():
            raise RuntimeError("Reconnect the expired Sendo Instagram grant.")
        try:
            token = _cipher().decrypt(record["page_token_encrypted"].encode()).decode()
        except Exception:
            raise RuntimeError("The saved Sendo Instagram grant needs to be reconnected.") from None
        page, ig, name = record["page_id"], record["id"], record["username"]
    else:
        page_token = bool(os.getenv("META_PAGE_ACCESS_TOKEN_SENDO"))
        token = os.getenv("META_PAGE_ACCESS_TOKEN_SENDO") or os.getenv("META_ACCESS_TOKEN_SENDO")
        page = os.getenv("META_PAGE_ID_SENDO", "")
        ig = os.getenv("META_INSTAGRAM_ACCOUNT_ID_SENDO", "")
        name = os.getenv("META_INSTAGRAM_USERNAME_SENDO", INSTAGRAM_USERNAME).strip().lstrip("@").lower()
        if not (token and page and ig):
            raise RuntimeError("Connect the Facebook Page linked to Sendo’s Instagram account.")
    _check_destination(page, ig, name)
    return {"store": STORE, "token": token, "page_id": page, "instagram_id": ig,
            "username": name, "version": oauth._version(), "explicit_page_token": "1" if page_token else "0"}


def _graph(token: str, path: str, params: dict) -> dict:
    response = requests.get(f"https://graph.facebook.com/{oauth._version()}/{path}",
                            headers={"Authorization": "Bearer " + token}, params=params, timeout=15)
    data = response.json()
    if not response.ok or data.get("error"):
        raise RuntimeError("Meta could not verify this Instagram grant. Reconnect the Sendo account.")
    return data


def _verify(cfg: dict) -> dict:
    page = _graph(cfg["token"], cfg["page_id"], {"fields": "id,instagram_business_account{id,username}"})
    ig = page.get("instagram_business_account") or {}
    name = _username(ig.get("username"))
    if page.get("id") != cfg["page_id"] or ig.get("id") != cfg["instagram_id"] or (cfg["username"] and name != cfg["username"]):
        raise AccountMismatch("The Page and linked Instagram account no longer match the Sendo connection.")
    _check_destination(page["id"], ig["id"], name)
    return {"ready": True, "id": ig["id"], "username": name, "page_id": page["id"]}


def account_status() -> dict:
    try:
        return _verify(credentials())
    except (RuntimeError, AccountMismatch) as error:
        reason = str(error)
    except Exception:
        reason = "Meta could not confirm the Sendo Instagram account."
    return {"ready": False, "id": None, "username": None, "page_id": None, "reason": reason}


@router.post("/connect")
def start(request: Request, body: ConnectBody):
    if not _get_admin(request):
        raise HTTPException(401, "System administrator sign-in required")
    try:
        name = _username(body.username)
        if name != INSTAGRAM_USERNAME:
            raise AccountMismatch("Connect the verified Sendo Instagram account @sendolivraison.")
    except AccountMismatch as error:
        raise HTTPException(422, str(error)) from None
    try:
        _cipher()
        redirect = oauth._callback_url()
        app_id, app_secret = oauth._credentials()
        if not app_id or not app_secret:
            raise ValueError("OAuth unavailable")
        pending = {"store": STORE, "purpose": "sendo_instagram", "username": name,
                   "nonce": secrets.token_urlsafe(24), "exp": int(time.time()) + 600}
        state = oauth._encode_state(pending)
    except (KeyError, TypeError, ValueError):
        raise HTTPException(503, "Configure Meta OAuth and encrypted connection storage.") from None
    db.set_app_setting(STORE, PENDING, pending)
    query = urlencode({"client_id": app_id, "redirect_uri": redirect, "response_type": "code",
                       "state": state, "scope": ",".join(SCOPES), "auth_type": "rerequest"})
    return {"data": {"url": f"https://www.facebook.com/{oauth._version()}/dialog/oauth?{query}"}}


def _select_page(token: str, name: str) -> dict:
    granted = _graph(token, "me/permissions", {}).get("data") or []
    if not set(SCOPES).issubset({s.get("permission") for s in granted if s.get("status") == "granted"}):
        raise PermissionError("Missing required permissions")
    matches = []
    params = {"limit": 100, "fields": "id,tasks,access_token,instagram_business_account{id,username}"}
    for _ in range(20):
        result = _graph(token, "me/accounts", params)
        for page in result.get("data") or []:
            ig = page.get("instagram_business_account") or {}
            if str(ig.get("username") or "").lower() == name:
                matches.append((page, ig))
        paging = result.get("paging") or {}
        if not paging.get("next"):
            break
        cursor = (paging.get("cursors") or {}).get("after")
        if not cursor or cursor == params.get("after"):
            raise RuntimeError("Incomplete Page discovery")
        params["after"] = cursor
    else:
        raise RuntimeError("Incomplete Page discovery")
    if len(matches) != 1:
        raise AccountMismatch("A unique matching account is required.")
    page, ig = matches[0]
    _check_destination(str(page.get("id") or ""), str(ig.get("id") or ""), name)
    content_tasks = {"MANAGE", "CREATE_CONTENT", "PROFILE_PLUS_FULL_CONTROL", "PROFILE_PLUS_CREATE_CONTENT"}
    if not page.get("access_token") or not content_tasks.intersection(page.get("tasks") or []):
        raise PermissionError("Meta Page content access is required")
    verified = _verify({"token": page["access_token"], "page_id": page["id"], "instagram_id": ig["id"], "username": name})
    return {"id": verified["id"], "page_id": verified["page_id"], "username": verified["username"],
            "page_token_encrypted": _cipher().encrypt(page["access_token"].encode()).decode()}


def _consume(state: dict, record: dict | None) -> bool:
    # A new connect attempt supersedes the old one, even during Meta discovery.
    # The state comparison and grant replacement share a database transaction.
    with db.SessionLocal.begin() as session:
        pk = db._mk_setting_pk(STORE, PENDING)
        raw = session.query(db.AppSetting.value).filter_by(pk=pk).scalar()
        if not raw or json.loads(raw) != state or state["exp"] < time.time():
            return False
        removed = session.query(db.AppSetting).filter_by(pk=pk, value=raw).delete(synchronize_session=False)
        if not removed:
            return False
        if record:
            session.merge(db.AppSetting(pk=db._mk_setting_pk(STORE, GRANT), store=STORE, key=GRANT,
                                        value=json.dumps(record), updated_at=db._now()))
        return True


def finish_connection(state: dict, code: str, error: str):
    result = "failed"
    record = None
    if state.get("store") == STORE and db.get_app_setting(STORE, PENDING) == state:
        if error or not code:
            result = "denied"
        else:
            try:
                grant = oauth.exchange_code(code)
                record = _select_page(grant["access_token"], _username(state["username"]))
                expires = int(grant.get("expires_in") or 0)
                record["expires_at"] = int(time.time()) + expires if expires > 0 else None
                result = "connected"
            except PermissionError:
                result = "permissions"
            except AccountMismatch:
                result = "account_mismatch"
            except Exception:
                result = "failed"
                record = None
        if not _consume(state, record):
            result = "failed"
    return RedirectResponse(f"/social-agent/sendo/?instagram={result}", status_code=302)
