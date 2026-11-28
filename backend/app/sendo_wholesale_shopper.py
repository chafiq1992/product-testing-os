"""Server-only native shopper grants and the linked-customer catalog adapter."""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import time

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException

from app import db, sendo_wholesale
from app.sendo_wholesale_chat import SendoChatIdentity

_TOKEN = re.compile(r"[A-Za-z0-9._-]{1,512}")
_NUMBER_ID = re.compile(r"[1-9][0-9]{0,15}")
_REFRESH_CODE = "shopper_access_needs_refresh"
_REFRESH_MESSAGE = "Ask the merchant to refresh their customer invitation, then try again."


def _cipher() -> Fernet | None:
    secret = (os.getenv("PRODUCT_TESTING_AUTH_SECRET") or "").strip()
    if not secret:
        return None
    key = hmac.new(secret.encode(), b"ptos:sendo:wholesale-shopper-grant:v1", hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _setting_key(account_id: str) -> str:
    return "sendo-shopper-grant:" + account_id


def _grant(account_id: str) -> str | None:
    from app.customer_accounts import CustomerPortalConfig

    cipher = _cipher()
    if cipher is None:
        return None
    with db.SessionLocal() as session:
        row = session.get(CustomerPortalConfig, _setting_key(account_id))
        encrypted = row.value if row else None
    if not encrypted:
        return None
    try:
        value = json.loads(cipher.decrypt(encrypted.encode()))
        token = value["token"]
        if value["account_id"] == account_id and value["expires_at"] > time.time() and _TOKEN.fullmatch(token):
            return token
    except (InvalidToken, ValueError, KeyError, TypeError):
        pass
    return None


def has_shopper_access(account_id: str) -> bool:
    return _grant(account_id) is not None


def _store_grant(account_id: str, encoded: str) -> None:
    from app.customer_accounts import CustomerPortalConfig

    with db.SessionLocal() as session:
        if session.get_bind().dialect.name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
        else:
            from sqlalchemy.dialects.postgresql import insert
        row = insert(CustomerPortalConfig).values(key=_setting_key(account_id), value=encoded)
        session.execute(row.on_conflict_do_update(index_elements=["key"], set_={"value": row.excluded.value}))
        session.commit()


async def refresh_shopper_access(identity: SendoChatIdentity) -> bool:
    """Refresh a linked merchant's grant only from its current vendor login."""
    from starlette.concurrency import run_in_threadpool

    cipher = _cipher()
    if cipher is None:
        return False
    try:
        result = await sendo_wholesale.vendor_json("POST", "/shopper/grant", identity.token)
    except HTTPException as exc:
        if exc.status_code == 404:  # Supports rolling out the portal before its upstream bridge.
            return False
        raise
    token, duration = result.get("token"), result.get("expires_in")
    if not isinstance(token, str) or not _TOKEN.fullmatch(token) or type(duration) is not int or duration < 1:
        raise HTTPException(502, "Sendo returned an invalid shopper grant")
    encoded = cipher.encrypt(json.dumps({
        "account_id": identity.account_id, "token": token,
        "expires_at": int(time.time()) + min(duration, 90 * 86400),
    }).encode()).decode()
    await run_in_threadpool(_store_grant, identity.account_id, encoded)
    return True


def _request(merchant: dict, method: str, path: str, *, params=None, payload=None) -> dict:
    token = _grant(merchant["account_id"])
    if token is None:
        raise HTTPException(503, {"error": _REFRESH_CODE, "message": _REFRESH_MESSAGE})
    try:
        return asyncio.run(sendo_wholesale.vendor_json(method, "/shopper" + path, token, params=params, payload=payload))
    except HTTPException as exc:
        if exc.status_code == 401:
            raise HTTPException(503, {"error": _REFRESH_CODE, "message": _REFRESH_MESSAGE}) from exc
        if exc.detail == "price_changed":
            raise HTTPException(422, {"error": "price_changed"}) from exc
        if exc.detail == "Insufficient product stock":
            raise HTTPException(422, {"error": "stock_changed"}) from exc
        raise


def catalog(merchant: dict) -> dict:
    products = []
    for offset in range(0, 10000, 100):
        page = _request(merchant, "GET", "/products", params=[("offset", str(offset)), ("limit", "100")])
        products.extend(page["items"])
        if not page["has_more"]:
            break
    else:
        raise HTTPException(503, "The shop catalog is too large to load. Contact the merchant.")
    groups = sorted({group for product in products for group in product["collection_ids"]}, key=str.casefold)
    return {
        "products": products, "collections": [{"id": group, "title": group} for group in groups],
        "currency": "MAD", "delivery_fee": "0.00",
    }


def _order_items(lines: list[dict]) -> list[dict]:
    result = []
    for line in lines:
        product_id, variant = line.get("product_id") or "", line.get("variant_id") or ""
        quantity = line.get("quantity")
        if not _NUMBER_ID.fullmatch(product_id) or type(quantity) is not int or not 1 <= quantity <= 100:
            raise HTTPException(422, "Choose a whole-item quantity from the shop catalog")
        if variant == f"p:{product_id}":
            variant_id = None
        elif variant.startswith("v:") and _NUMBER_ID.fullmatch(variant[2:]):
            variant_id = int(variant[2:])
        else:
            raise HTTPException(422, "Choose a variant from the shop catalog")
        result.append({"product_id": int(product_id), "variant_id": variant_id, "quantity": quantity})
    return result


def place_order(merchant: dict, payload: dict, customer: dict) -> dict:
    address = payload.get("address") or {}
    if not payload.get("expected_total") or not address.get("address1") or not address.get("city"):
        raise HTTPException(422, "Review the total and enter a delivery address and city")
    return _request(merchant, "POST", "/orders", payload={
        "shopper_id": customer["sub"], "request_id": payload["request_id"], "expected_total": payload["expected_total"],
        "customer": {"name": payload["customer_name"], "phone": customer["phone"],
                     "address": address["address1"], "city": address["city"]},
        "items": _order_items(payload["line_items"]), "note": payload["note"],
    })


def refresh_order(merchant: dict, order_id: str, customer_id: str) -> dict:
    from uuid import UUID

    return _request(merchant, "GET", f"/orders/{UUID(order_id)}", params=[("shopper_id", customer_id)])
