"""Assigned-agent order search, reusable filters, and verified order-item images.

This router is self-authenticated because /api/confirmation/* is excluded from
the operator gate. Every operation binds an active confirmation agent to its
token's store; image access also requires the order's current assignment tags.
"""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import importlib
import ipaddress
import json
import logging
import re
import socket
import threading
import time
from typing import Literal
from urllib.parse import urlencode, urljoin, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, model_validator
import requests

from app import db
from app.integrations import shopify_client as shopify
from app.product_controls import _config as _strict_config, _gql
from app.tenant_context import current_workspace

router = APIRouter(prefix="/api/confirmation/tools", tags=["confirmation-tools"])
log = logging.getLogger(__name__)
MAX_SCAN = 800
MAX_IMAGE_BYTES = 20_000_000
_views_lock = threading.Lock()

CANDIDATES_QUERY = """
query ConfirmationOrderCandidates($first: Int!, $after: String, $query: String!) {
  orders(first: $first, after: $after, query: $query, sortKey: CREATED_AT, reverse: true) {
    edges {
      cursor
      node { id name tags cancelledAt closed displayFulfillmentStatus }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""


class ToolError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def _failure(exc: Exception) -> JSONResponse:
    if isinstance(exc, ToolError):
        return JSONResponse(status_code=exc.status, content={"error": exc.code, "message": exc.message})
    log.exception("Confirmation order tool failed")
    return JSONResponse(status_code=502, content={"error": "shopify_request_failed", "message": "The request could not be completed. Retry or check this store's Shopify connection."})


def _main():
    return importlib.import_module("app.main")


def _agent_scope(request: Request, store: str) -> tuple[str, str, list[str], dict]:
    main = _main()
    agent = main._get_confirmation_agent(request)
    if not agent:
        raise ToolError("unauthorized", "Please sign in again.", 401)
    label = main._canonical_store_label(store)
    token_store = main._canonical_store_label(agent.get("store"))
    if not label or not token_store or label != token_store or current_workspace():
        raise ToolError("forbidden", "This session does not have access to that store.", 403)
    email = str(agent.get("sub") or "").strip().lower()
    users = main._load_confirmation_users(label)
    if not email or not any(str(user.get("email") or "").strip().lower() == email for user in users):
        raise ToolError("unauthorized", "This agent is no longer active. Please sign in again.", 401)
    tags = main._confirmation_agent_tags(users, email)
    _, cfg = _strict_config(label)
    return label, email, tags, cfg


def _tags(raw) -> list[str]:
    if isinstance(raw, list):
        return [str(tag).strip() for tag in raw if str(tag).strip()]
    return [value.strip() for value in str(raw or "").split(",") if value.strip()]


class TagRule(BaseModel):
    mode: Literal["include", "exclude"]
    tag: str = Field(min_length=1, max_length=255)

    @model_validator(mode="after")
    def clean(self):
        self.tag = self.tag.strip()
        if not self.tag or "," in self.tag or any(ord(char) < 32 for char in self.tag):
            raise ValueError("Use one complete tag per rule, without commas or line breaks.")
        return self


class CodFilter(BaseModel):
    mode: Literal["off", "relative", "range"] = "off"
    prefix: str = Field(default="cod", min_length=1, max_length=32)
    past_days: int = Field(default=10, ge=0, le=3660)
    future_days: int = Field(default=10, ge=0, le=3660)
    start: str | None = None
    end: str | None = None
    only_malformed: bool = False

    @model_validator(mode="after")
    def clean(self):
        self.prefix = self.prefix.strip()
        if not self.prefix or any(ord(char) < 32 for char in self.prefix):
            raise ValueError("Enter a non-empty date-tag prefix.")
        if self.mode == "range":
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.start or "") or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", self.end or ""):
                    raise ValueError()
                start, end = date.fromisoformat(self.start), date.fromisoformat(self.end)
                if end < start:
                    raise ValueError()
            except (TypeError, ValueError):
                raise ValueError("Choose a valid inclusive date range with the end on or after the start.")
        return self


class OrderFilters(BaseModel):
    search: str = Field(default="", max_length=200)
    order_status: Literal["open", "closed", "cancelled", "any"] = "open"
    fulfillment_status: Literal["unfulfilled", "partial", "fulfilled", "any"] = "unfulfilled"
    hide_confirmed: bool = True
    tag_rules: list[TagRule] = Field(default_factory=list, max_length=20)
    cod: CodFilter = Field(default_factory=CodFilter)

    @model_validator(mode="after")
    def clean(self):
        self.search = self.search.strip()
        if any(ord(char) < 32 for char in self.search):
            raise ValueError("Search must be a single line.")
        if self.cod.mode != "off" or self.cod.only_malformed:
            self.hide_confirmed = False
        return self


class OrdersRequest(BaseModel):
    store: str = Field(min_length=1, max_length=100)
    limit: int = Field(default=50, ge=1, le=50)
    cursor: str | None = Field(default=None, max_length=4096)
    filters: OrderFilters = Field(default_factory=OrderFilters)


def _today() -> date:
    return datetime.now(ZoneInfo("Africa/Casablanca")).date()


def cod_range(cod: CodFilter, today: date | None = None) -> tuple[date, date] | None:
    if cod.mode == "relative":
        today = today or _today()
        return today - timedelta(days=cod.past_days), today + timedelta(days=cod.future_days)
    if cod.mode == "range":
        return date.fromisoformat(cod.start), date.fromisoformat(cod.end)
    return None


def cod_date(tag: str, prefix: str = "cod") -> date | None:
    match = re.fullmatch(re.escape(prefix) + r" (\d{2})/(\d{2})/(\d{2})", tag, flags=re.IGNORECASE)
    if not match:
        return None
    day, month, year = (int(value) for value in match.groups())
    try:
        return date(2000 + year, month, day)
    except ValueError:
        return None


def malformed_cod_tags(tags: list[str], prefix: str = "cod") -> list[str]:
    # Exclude words such as 'coding', but retain missing-space/date separators.
    starts = re.compile(r"^" + re.escape(prefix) + r"(?![A-Za-z])", flags=re.IGNORECASE)
    return [tag for tag in tags if starts.match(tag) and cod_date(tag, prefix) is None]


def matches_order(order: dict, filters: OrderFilters, window: tuple[date, date] | None) -> bool:
    cancelled = bool(order.get("cancelled_at") or order.get("canceled_at"))
    closed = bool(order.get("closed_at") or order.get("_closed"))
    if filters.order_status == "open" and (cancelled or closed):
        return False
    if filters.order_status == "closed" and (not closed or cancelled):
        return False
    if filters.order_status == "cancelled" and not cancelled:
        return False
    fulfilled = str(order.get("fulfillment_status") or "unfulfilled").lower()
    if filters.fulfillment_status != "any" and fulfilled != filters.fulfillment_status:
        return False
    tags = _tags(order.get("tags"))
    tag_set = {tag.casefold() for tag in tags}
    if filters.hide_confirmed and shopify.has_cod_tag(tags):
        return False
    for rule in filters.tag_rules:
        present = rule.tag.casefold() in tag_set
        if (rule.mode == "include" and not present) or (rule.mode == "exclude" and present):
            return False
    if window and any(window[0] <= parsed <= window[1] for tag in tags if (parsed := cod_date(tag, filters.cod.prefix)) is not None):
        return False
    if filters.cod.only_malformed and not malformed_cod_tags(tags, filters.cod.prefix):
        return False
    return True


def _quote(term: str) -> str:
    return '"' + term.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _candidate_query(filters: OrderFilters) -> str:
    parts = []
    if filters.order_status != "any":
        parts.append(f"status:{filters.order_status}")
    if filters.fulfillment_status != "any":
        parts.append(f"fulfillment_status:{filters.fulfillment_status}")
    search = filters.search
    if search:
        if re.fullmatch(r"#?\d+", search):
            number = search.lstrip("#")
            parts.append(f"(name:{_quote(number)} OR name:{_quote('#' + number)} OR id:{number})")
        elif "@" in search and " " not in search:
            parts.append("email:" + _quote(search))
        else:
            parts.append(_quote(search))
    # Tag filters deliberately remain exact server-side Python predicates:
    # Shopify's tokenized search must not hide malformed lookalike COD tags.
    return " AND ".join(parts)


def _filter_hash(filters: OrderFilters, window) -> str:
    payload = {"filters": filters.model_dump(), "cod_range": [value.isoformat() for value in window] if window else None}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _cursor_encode(after: str, store: str, email: str, digest: str) -> str:
    value = {"v": 1, "after": after, "store": store, "email": email, "filters": digest, "iat": int(time.time())}
    body = base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode().rstrip("=")
    secret = _main()._confirmation_secret()
    signature = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    return body + "." + signature


def _cursor_decode(cursor: str | None, store: str, email: str, digest: str) -> str | None:
    if not cursor:
        return None
    try:
        body, signature = cursor.rsplit(".", 1)
        expected = hmac.new(_main()._confirmation_secret(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError()
        value = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if value.get("v") != 1 or value.get("store") != store or value.get("email") != email or value.get("filters") != digest:
            raise ValueError()
        if not isinstance(value.get("after"), str) or not value["after"] or len(value["after"]) > 2048 or not 0 <= time.time() - int(value["iat"]) <= 86400:
            raise ValueError()
        return value["after"]
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise ToolError("invalid_cursor", "The filters or date window changed. Apply the filters again.", 409)


def _rest(cfg: dict, path: str) -> dict:
    response = shopify._timed_request("GET", cfg["GQL"].rsplit("/graphql.json", 1)[0] + path,
                                       headers=cfg["HEADERS"], auth=cfg["AUTH"], timeout=(5, 35))
    if response.status_code == 404:
        raise ToolError("not_found", "The order or product is no longer available.", 404)
    response.raise_for_status()
    value = response.json()
    if not isinstance(value, dict):
        raise ToolError("invalid_shopify_response", "Shopify returned incomplete data. Please retry.", 502)
    return value


def _candidate_order(node: dict) -> dict:
    status = str(node.get("displayFulfillmentStatus") or "").lower()
    return {"id": str(node.get("id") or "").split("/")[-1], "tags": node.get("tags") or [],
            "cancelled_at": node.get("cancelledAt"), "_closed": node.get("closed") is True,
            "fulfillment_status": {"partially_fulfilled": "partial"}.get(status, status or "unfulfilled")}


def _shape_order(order: dict, cfg: dict, filters: OrderFilters, images: dict) -> dict:
    main = _main()
    tags = _tags(order.get("tags"))
    customer, ship, bill = order.get("customer") or {}, order.get("shipping_address") or {}, order.get("billing_address") or {}
    ship_name = str(ship.get("name") or "").split()
    phone = order.get("phone") or ship.get("phone") or customer.get("phone") or ""
    items = []
    for line in order.get("line_items") or []:
        qty = int(line.get("quantity") or 0)
        try:
            total = float(line.get("price") or 0) * qty
        except (TypeError, ValueError):
            total = None
        items.append({key: line.get(key) for key in ("title", "variant_title", "sku", "product_id", "variant_id", "price")}
                     | {"id": str(line.get("id") or ""), "quantity": qty, "total_price": total,
                        "image_url": (images.get(str(line.get("product_id"))) or {}).get("image")})
    oid = str(order.get("id"))
    shop = urlsplit(cfg["GQL"]).hostname
    return ({key: order.get(key) for key in ("name", "created_at", "processed_at", "total_price", "currency", "financial_status", "fulfillment_status", "email", "cancelled_at", "closed_at")}
        | {"id": oid, "tags": tags, "phone": str(phone), "shipping_address": ship, "billing_address": bill,
           "customer": {"first_name": customer.get("first_name") or ship.get("first_name") or (ship_name[0] if ship_name else None),
                        "last_name": customer.get("last_name") or ship.get("last_name") or (" ".join(ship_name[1:]) if len(ship_name) > 1 else None),
                        "email": customer.get("email") or order.get("email"), "phone": customer.get("phone") or phone},
           "line_items": items, "malformed_cod_tags": malformed_cod_tags(tags, filters.cod.prefix),
           "actions_available": main._confirmation_order_is_visible(order, tags),
           "shopify_admin_url": f"https://{shop}/admin/orders/{oid}"})


def _list_orders(request: Request, body: OrdersRequest) -> dict:
    store, email, assigned_tags, cfg = _agent_scope(request, body.store)
    window = cod_range(body.filters.cod)
    digest = _filter_hash(body.filters, window)
    after = _cursor_decode(body.cursor, store, email, digest)
    selected, scanned, has_more = [], 0, False
    assigned = {tag.casefold() for tag in assigned_tags}
    # GraphQL's aggregated display statuses (OPEN, RESTOCKED, ON_HOLD,
    # SCHEDULED, etc.) are not equivalent to REST fulfillment_status. Let the
    # coarse Shopify query narrow candidates, then enforce the requested REST
    # state only after fetching current details so no eligible edge is skipped.
    candidate_filters = body.filters.model_copy(update={"fulfillment_status": "any"})
    if assigned:
        while scanned < MAX_SCAN and len(selected) < body.limit:
            connection = (_gql(cfg, CANDIDATES_QUERY, {"first": min(100, MAX_SCAN - scanned), "after": after, "query": _candidate_query(body.filters)}) or {}).get("orders")
            if not isinstance(connection, dict) or not isinstance(connection.get("edges"), list) or not isinstance(connection.get("pageInfo"), dict):
                raise ToolError("invalid_shopify_response", "Shopify did not return a complete order page.", 502)
            edges = connection["edges"]
            page_more = connection["pageInfo"].get("hasNextPage") is True
            if not edges:
                if page_more:
                    raise ToolError("invalid_shopify_response", "Shopify returned an empty continuation page. Retry the search.", 502)
                has_more = False
                break
            for index, edge in enumerate(edges):
                cursor = edge.get("cursor")
                if not isinstance(cursor, str) or not cursor or cursor == after:
                    raise ToolError("invalid_shopify_response", "Shopify could not continue the order search.", 502)
                after = cursor
                scanned += 1
                candidate = _candidate_order(edge.get("node") or {})
                if assigned.intersection(tag.casefold() for tag in _tags(candidate["tags"])) and matches_order(candidate, candidate_filters, window):
                    if candidate["id"].isdigit():
                        selected.append(candidate["id"])
                has_more = index < len(edges) - 1 or page_more
                if len(selected) == body.limit or scanned == MAX_SCAN:
                    break
            if not has_more:
                break
    out = []
    if selected:
        orders = _rest(cfg, "/orders.json?" + urlencode({"ids": ",".join(selected), "status": "any", "limit": 250})).get("orders")
        if not isinstance(orders, list):
            raise ToolError("invalid_shopify_response", "Shopify did not return the selected orders.", 502)
        by_id = {str(order.get("id")): order for order in orders if isinstance(order, dict)}
        # Re-check assignment/status/tags against current order details before exposure.
        visible = [by_id[oid] for oid in selected if oid in by_id and assigned.intersection(tag.casefold() for tag in _tags(by_id[oid].get("tags"))) and matches_order(by_id[oid], body.filters, window)]
        product_ids = list({str(line.get("product_id")) for order in visible for line in order.get("line_items") or [] if str(line.get("product_id") or "").isdigit()})
        try:
            images = shopify.get_products_brief(product_ids, store=store) if product_ids else {}
        except Exception:
            images = {}
        out = [_shape_order(order, cfg, body.filters, images) for order in visible]
    return {"orders": out, "next_cursor": _cursor_encode(after, store, email, digest) if has_more and after else None,
            "has_more": has_more, "scanned": scanned, "assignment_configured": bool(assigned_tags),
            "cod_range": {"start": window[0].isoformat(), "end": window[1].isoformat()} if window else None}


@router.post("/orders")
def list_orders(request: Request, body: OrdersRequest):
    try:
        return {"data": _list_orders(request, body)}
    except Exception as exc:
        return _failure(exc)


class ViewRequest(BaseModel):
    store: str = Field(min_length=1, max_length=100)
    id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    name: str = Field(min_length=1, max_length=80)
    filters: OrderFilters

    @model_validator(mode="after")
    def clean(self):
        self.name = self.name.strip()
        if not self.name or any(ord(char) < 32 for char in self.name):
            raise ValueError("Enter a view name on one line.")
        return self


def _view_key(email: str) -> str:
    return "confirmation_filter_views:v1:" + hashlib.sha256(email.encode()).hexdigest()


def _views(store: str, email: str) -> list[dict]:
    value = db.get_app_setting(store, _view_key(email))
    if not isinstance(value, list):
        return []
    views = []
    for view in value[:50]:
        try:
            if not isinstance(view, dict) or not re.fullmatch(r"[a-f0-9]{32}", view.get("id") or ""):
                continue
            parsed = ViewRequest(store=store, id=view["id"], name=view["name"], filters=view["filters"])
            views.append({"id": parsed.id, "name": parsed.name, "filters": parsed.filters.model_dump(), "updated_at": str(view.get("updated_at") or "")})
        except (TypeError, ValueError, KeyError):
            continue
    return views


@router.get("/views")
def list_views(request: Request, store: str):
    try:
        store, email, _, _ = _agent_scope(request, store)
        return {"data": {"views": _views(store, email)}}
    except Exception as exc:
        return _failure(exc)


@router.put("/views")
def save_view(request: Request, body: ViewRequest):
    try:
        store, email, _, _ = _agent_scope(request, body.store)
        with _views_lock:
            views = _views(store, email)
            if body.id and not any(view["id"] == body.id for view in views):
                raise ToolError("view_not_found", "This saved view was deleted or belongs to another account.", 404)
            if not body.id and len(views) >= 50:
                raise ToolError("view_limit", "Remove an old saved view before adding another.")
            view = {"id": body.id or uuid4().hex, "name": body.name, "filters": body.filters.model_dump(), "updated_at": datetime.now(timezone.utc).isoformat()}
            views = [view if old["id"] == view["id"] else old for old in views] if body.id else [*views, view]
            db.set_app_setting(store, _view_key(email), views)
        return {"data": {"view": view}}
    except Exception as exc:
        return _failure(exc)


@router.delete("/views/{view_id}")
def delete_view(request: Request, view_id: str, store: str):
    try:
        store, email, _, _ = _agent_scope(request, store)
        with _views_lock:
            views = _views(store, email)
            remaining = [view for view in views if view["id"] != view_id]
            if len(remaining) == len(views):
                raise ToolError("view_not_found", "This saved view no longer exists.", 404)
            db.set_app_setting(store, _view_key(email), remaining)
        return {"data": {"deleted": True}}
    except Exception as exc:
        return _failure(exc)


def _id(value: str, resource: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]{0,29}", value or ""):
        raise ToolError("invalid_id", f"Choose a valid {resource}.")
    return value


def _authorized_line(request: Request, store: str, order_id: str, line_item_id: str):
    store, _, assigned_tags, cfg = _agent_scope(request, store)
    order_id, line_item_id = _id(order_id, "order"), _id(line_item_id, "order item")
    order = _rest(cfg, f"/orders/{order_id}.json?fields=id,tags,line_items").get("order") or {}
    if not order or str(order.get("id")) != order_id:
        raise ToolError("not_found", "This order is no longer available.", 404)
    if not {tag.casefold() for tag in assigned_tags}.intersection(tag.casefold() for tag in _tags(order.get("tags"))):
        raise ToolError("forbidden", "This order is not assigned to your account.", 403)
    line = next((item for item in order.get("line_items") or [] if str(item.get("id")) == line_item_id), None)
    if line is None:
        raise ToolError("not_found", "This item is not on the selected order.", 404)
    return store, cfg, line


def _image_url_allowed(source: str, shop: str) -> bool:
    url = urlsplit(source)
    return bool(url.scheme == "https" and url.hostname and url.hostname.lower() in {"cdn.shopify.com", shop.lower()}
                and not url.username and not url.password and url.port in (None, 443))


def _gallery(request: Request, store: str, order_id: str, line_item_id: str):
    store, cfg, line = _authorized_line(request, store, order_id, line_item_id)
    pid, vid = str(line.get("product_id") or ""), str(line.get("variant_id") or "")
    images, variant_image_id = [], None
    title, variant_title = str(line.get("title") or "Product"), str(line.get("variant_title") or "")
    shop = urlsplit(cfg["GQL"]).hostname
    if pid.isdigit():
        try:
            records = _rest(cfg, f"/products/{pid}/images.json?limit=250").get("images") or []
        except ToolError as exc:
            if exc.status != 404:
                raise
            records = []
        if vid.isdigit():
            try:
                variant = _rest(cfg, f"/variants/{vid}.json?fields=id,product_id,image_id").get("variant") or {}
                if str(variant.get("product_id")) == pid:
                    variant_image_id = str(variant.get("image_id") or "")
            except ToolError as exc:
                if exc.status != 404:
                    raise
        for image in records:
            image_id, source = str(image.get("id") or ""), str(image.get("src") or "")
            if not image_id.isdigit() or not _image_url_allowed(source, shop):
                continue
            is_variant = bool(vid and (image_id == variant_image_id or vid in {str(value) for value in image.get("variant_ids") or []}))
            images.append({"id": image_id, "url": source, "kind": "variant" if is_variant else "product",
                           "alt": str(image.get("alt") or title),
                           "download_url": f"/api/confirmation/tools/orders/{order_id}/items/{line_item_id}/images/{image_id}/download?" + urlencode({"store": store})})
        images.sort(key=lambda image: 0 if image["kind"] == "variant" else 1)
    return {"images": images, "product_title": title, "variant_title": variant_title, "variant_id": vid}, cfg


@router.get("/orders/{order_id}/items/{line_item_id}/images")
def item_images(request: Request, order_id: str, line_item_id: str, store: str):
    try:
        data, _ = _gallery(request, store, order_id, line_item_id)
        return {"data": data}
    except Exception as exc:
        return _failure(exc)


def _download_image(source: str, shop: str) -> tuple[bytes, str]:
    for _ in range(4):
        if not _image_url_allowed(source, shop):
            raise ToolError("image_unavailable", "This image is not hosted on an approved Shopify image host.", 400)
        url = urlsplit(source)
        addresses = socket.getaddrinfo(url.hostname, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(value[4][0]).is_global for value in addresses):
            raise ToolError("image_unavailable", "This image host is not publicly accessible.")
        with requests.get(source, timeout=(5, 25), stream=True, allow_redirects=False) as response:
            if response.is_redirect:
                source = urljoin(source, response.headers.get("location") or "")
                continue
            response.raise_for_status()
            mime = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if mime not in {"image/jpeg", "image/png", "image/webp", "image/gif", "image/avif"}:
                raise ToolError("image_unavailable", "This file is not a supported product image.")
            try:
                if int(response.headers.get("Content-Length") or 0) > MAX_IMAGE_BYTES:
                    raise ToolError("image_too_large", "This image is too large to download (maximum 20 MB).")
            except ValueError:
                pass
            content = bytearray()
            for chunk in response.iter_content(65536):
                content.extend(chunk)
                if len(content) > MAX_IMAGE_BYTES:
                    raise ToolError("image_too_large", "This image is too large to download (maximum 20 MB).")
            if not content:
                raise ToolError("image_unavailable", "This image is empty.")
            return bytes(content), mime
    raise ToolError("image_unavailable", "The image redirected too many times.")


@router.get("/orders/{order_id}/items/{line_item_id}/images/{image_id}/download")
def download_item_image(request: Request, order_id: str, line_item_id: str, image_id: str, store: str):
    try:
        _id(image_id, "image")
        data, cfg = _gallery(request, store, order_id, line_item_id)
        image = next((image for image in data["images"] if image["id"] == image_id), None)
        if image is None:
            raise ToolError("not_found", "This image no longer belongs to the order item.", 404)
        content, mime = _download_image(image["url"], urlsplit(cfg["GQL"]).hostname)
        extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif", "image/avif": "avif"}[mime]
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{data['product_title']}-{data['variant_title']}").strip("-.")[:100] or "product"
        return Response(content, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{name}-{image_id}.{extension}"', "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
    except Exception as exc:
        return _failure(exc)
