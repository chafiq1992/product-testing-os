"""Bind the shared inbox to the current native wholesale access grant."""

from dataclasses import dataclass, field
from html import escape
import re
from typing import Mapping

from fastapi import HTTPException


CHAT_ID_PREFIX = "sendo-vendor:"
_ACCOUNT_ID = re.compile(r"[1-9][0-9]*:[1-9][0-9]*")


@dataclass(frozen=True)
class SendoChatIdentity:
    merchant_id: int
    vendor_id: int
    name: str
    token: str = field(repr=False)

    @property
    def account_id(self) -> str:
        return f"{self.merchant_id}:{self.vendor_id}"

    @property
    def chat_id(self) -> str:
        return CHAT_ID_PREFIX + self.account_id


async def read_chat_identity(headers: Mapping[str, str]) -> SendoChatIdentity:
    from app.auth_gate import _cookies
    from app.sendo_wholesale import SENDO_VENDOR_COOKIE, read_vendor_session

    token = _cookies(headers).get(SENDO_VENDOR_COOKIE)
    if not token:
        raise HTTPException(401, "Sendo vendor sign-in required")

    identity, verified_token = await read_vendor_session(token)
    return SendoChatIdentity(
        identity["merchant_id"], identity["vendor_id"], identity["vendor_name"] or "Vendor", verified_token,
    )


def linked_merchant(account_id: str, locator: str | None) -> dict | None:
    """Use a locally verified chat profile for a customer link while the vendor is offline."""
    from app.chat import get_account
    from app.sendo_wholesale_shopper import has_shopper_access

    if not _ACCOUNT_ID.fullmatch(account_id):
        return None
    chat_id = CHAT_ID_PREFIX + account_id
    if locator and locator != chat_id:
        return None
    profile = get_account(chat_id)
    if profile is None or profile.get("kind") != "sendo":
        return None
    return {
        "kind": "sendo", "account_id": account_id, "locator": chat_id,
        "name": profile["name"], "avatar": profile["avatar"], "chat_id": chat_id,
        "chat_only": not has_shopper_access(account_id), "requires_delivery": True,
    }


def register_chat_profile(identity: SendoChatIdentity) -> dict:
    from sqlalchemy.exc import IntegrityError
    from app.chat import upsert_account

    fields = {"handle": identity.name, "name": identity.name, "kind": "sendo", "touch": True}
    try:
        return upsert_account(identity.chat_id, **fields)
    except IntegrityError:
        # The websocket handshake can create the same account first.
        return upsert_account(identity.chat_id, **fields)


def _chat_product(row: dict) -> dict | None:
    if row.get("status") != "active":
        return None
    images = []
    for item in row.get("images") or []:
        url = item.get("url") or item.get("src") if isinstance(item, dict) else item
        if isinstance(url, str) and url.startswith(("http://", "https://", "/")) and not url.startswith("//"):
            images.append(url)
    variants = [
        {"id": str(item["id"]), "title": item.get("title") or "Default", "price": str(item["price"]),
         "available": item["stock"], "sku": item.get("sku") or ""}
        for item in row.get("variants") or []
    ] or [{"id": str(row["id"]), "title": "Default", "price": str(row["price"]),
           "available": row["stock"], "sku": row.get("sku") or ""}]
    in_stock = [item for item in variants if item["available"] > 0]
    if not in_stock:
        return None
    prices = [float(item["price"]) for item in in_stock]
    return {
        "id": str(row["id"]), "handle": row.get("slug") or "", "title": row["name"],
        "description_html": escape(row.get("description") or "").replace("\n", "<br>"),
        "image": images[0] if images else "", "images": images, "price_min": min(prices), "price_max": max(prices),
        "available": sum(item["available"] for item in in_stock), "created_at": row.get("created_at"), "variants": variants,
    }


async def catalog(identity: SendoChatIdentity, product_id: str | None = None) -> dict | None:
    from app.sendo_wholesale import fetch_vendor_records, vendor_json

    if product_id is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,15}", product_id):
            return None
        return _chat_product(await vendor_json("GET", f"/products/{product_id}", identity.token))

    products = []
    for offset in range(0, 1000, 100):
        page = await fetch_vendor_records(identity.token, "products", params=[("offset", str(offset)), ("limit", "100")])
        for row in page.get("items", []):
            if product := _chat_product(row):
                products.append(product)
        if not page.get("has_more"):
            break
    products.sort(key=lambda row: row["title"].casefold())
    return {"vendor": {"id": identity.chat_id, "name": identity.name}, "products": products, "count": len(products)}
