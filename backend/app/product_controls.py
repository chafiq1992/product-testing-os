"""Operator product tags and explicitly confirmed ON HAND inventory corrections.

The application AuthGateMiddleware protects this router. These write operations
are deliberately absent from the Sendo workspace route allowlist.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from uuid import uuid4

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool

from app import db
from app.integrations import shopify_client as shopify
from app.shopify_store_registry import canonical_store_label, store_env_value
from app.tenant_context import current_workspace

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/shopify/product-controls", tags=["product-controls"])

TAGS_QUERY = """
query ProductControlTags($after: String) {
  productTags(first: 250, after: $after) {
    nodes
    pageInfo { hasNextPage endCursor }
  }
}
"""
ADD_TAG_MUTATION = """
mutation ProductControlAddTag($id: ID!, $tags: [String!]!) {
  tagsAdd(id: $id, tags: $tags) {
    node { ... on Product { id tags } }
    userErrors { field message }
  }
}
"""
REMOVE_TAG_MUTATION = """
mutation ProductControlRemoveTag($id: ID!, $tags: [String!]!) {
  tagsRemove(id: $id, tags: $tags) {
    node { ... on Product { id tags } }
    userErrors { field message }
  }
}
"""
VARIANTS_QUERY = """
query ProductControlVariants($id: ID!, $after: String) {
  product(id: $id) {
    id
    variants(first: 20, after: $after) {
      nodes {
        id
        inventoryItem {
          id tracked
          inventoryLevels(first: 10) {
            nodes { location { id } quantities(names: ["on_hand"]) { name quantity } }
            pageInfo { hasNextPage endCursor }
          }
        }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
LEVELS_QUERY = """
query ProductControlLevels($id: ID!, $after: String) {
  inventoryItem(id: $id) {
    id
    inventoryLevels(first: 250, after: $after) {
      nodes { location { id } quantities(names: ["on_hand"]) { name quantity } }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""
CAPABILITIES_QUERY = """
query ProductControlCapabilities {
  __type(name: "InventoryQuantityInput") { inputFields { name } }
  __schema { directives { name } }
}
"""
SET_QUANTITIES_MUTATION = """
mutation ProductControlZeroInventory($input: InventorySetQuantitiesInput!) {
  inventorySetQuantities(input: $input) {
    inventoryAdjustmentGroup { reason }
    userErrors { field message code }
  }
}
"""
SET_QUANTITIES_IDEMPOTENT_MUTATION = """
mutation ProductControlZeroInventory($input: InventorySetQuantitiesInput!, $key: String!) {
  inventorySetQuantities(input: $input) @idempotent(key: $key) {
    inventoryAdjustmentGroup { reason }
    userErrors { field message code }
  }
}
"""


class ControlError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, **details):
        self.code, self.message, self.status, self.details = code, message, status, details
        super().__init__(message)


def _failure(exc: Exception):
    if isinstance(exc, ControlError):
        return JSONResponse(status_code=exc.status, content={
            "error": exc.code, "message": exc.message, "details": exc.details,
        })
    logger.exception("Shopify product control failed")
    return JSONResponse(status_code=502, content={
        "error": "shopify_product_control_failed",
        "message": "Shopify could not complete the request. Refresh the product before trying again.",
    })


def _config(store: str) -> tuple[str, dict]:
    label = canonical_store_label(store)
    if not label:
        raise ControlError("store_required", "Choose the product's Shopify store.")
    if current_workspace():
        raise ControlError("forbidden", "Product controls require operator access.", 403)
    if re.fullmatch(r"m[1-9][0-9]{0,9}", label):
        raise ControlError("forbidden", "Merchant workspace inventory is outside these product controls.", 403)
    # Unlike legacy read helpers, writes must never fall through to another
    # store's base credentials when a selected label is unconfigured.
    shop, _ = store_env_value("SHOPIFY_SHOP_DOMAIN", label)
    token, _ = store_env_value("SHOPIFY_ACCESS_TOKEN", label)
    key, _ = store_env_value("SHOPIFY_API_KEY", label)
    password, _ = store_env_value("SHOPIFY_PASSWORD", label)
    rec = db.get_app_setting(label, "shopify_oauth") or {}
    if isinstance(rec, dict):
        oauth_shop = shopify._normalize_shop_domain(str(rec.get("shop") or "")).lower()
        if not shop:
            shop = oauth_shop
        if not token and shopify._normalize_shop_domain(shop).lower() == oauth_shop:
            token = str(rec.get("access_token") or "")
    shop = shopify._normalize_shop_domain(shop).lower()
    if not shop or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.myshopify\.com", shop):
        raise ControlError("store_not_configured", "This store has no explicit Shopify connection.")
    base_shop = shopify._normalize_shop_domain(os.getenv("SHOPIFY_SHOP_DOMAIN", "")).lower()
    if shop == base_shop:
        token = token or os.getenv("SHOPIFY_ACCESS_TOKEN", "")
        key = key or os.getenv("SHOPIFY_API_KEY", "")
        password = password or os.getenv("SHOPIFY_PASSWORD", "")
    if not token and not (key and password):
        raise ControlError("store_not_connected", "Connect this Shopify store before editing products.")
    version, _ = store_env_value("SHOPIFY_API_VERSION", label)
    version = version or os.getenv("SHOPIFY_API_VERSION", "2025-07")
    return label, {
        "GQL": f"https://{shop}/admin/api/{version}/graphql.json",
        "HEADERS": {"Content-Type": "application/json", **({"X-Shopify-Access-Token": token} if token else {})},
        "AUTH": None if token else (key, password),
    }


def _gql(cfg: dict, query: str, variables: dict) -> dict:
    # No automatic mutation retries: a timeout may follow a committed write.
    response = shopify._timed_request(
        "POST", cfg["GQL"], headers=cfg["HEADERS"], auth=cfg["AUTH"],
        json={"query": query, "variables": variables}, timeout=(5, 45),
    )
    response.raise_for_status()
    body = response.json()
    if body.get("errors"):
        errors = [{"message": str(e.get("message") or "Shopify query error")} for e in body["errors"]]
        raise ControlError("shopify_query_failed", "Shopify rejected the request. Check this store's app permissions.", 502, errors=errors)
    if not isinstance(body.get("data"), dict):
        raise ControlError("shopify_empty_response", "Shopify did not return product data.", 502)
    return body["data"]


def _pid(value: str) -> str:
    value = str(value or "").strip()
    if not re.fullmatch(r"[1-9][0-9]*", value):
        raise ControlError("invalid_product_id", "A valid product ID is required.")
    return value


def _next_page(connection: dict, cursor: str | None) -> str | None:
    page = connection.get("pageInfo")
    if not isinstance(page, dict) or "hasNextPage" not in page:
        raise ControlError("shopify_incomplete_response", "Shopify returned incomplete pagination data.", 502)
    if not page["hasNextPage"]:
        return None
    next_cursor = page.get("endCursor")
    if not next_cursor or next_cursor == cursor:
        raise ControlError("shopify_incomplete_response", "Shopify could not continue the product listing.", 502)
    return next_cursor


def _invalidate(store: str, pid: str) -> None:
    for label in {store, "nouralibas" if store == "irrakids" else store}:
        shopify._PRODUCT_BRIEF_CACHE.pop(f"{label}::{pid}", None)
    try:
        db.set_app_settings(store, {
            shopify._product_cache_key(kind, pid): {"ts": 0, "data": None}
            for kind in ("brief", "inventory")
        })
    except Exception:
        logger.exception("Could not invalidate product cache store=%s product=%s", store, pid)
    # main owns the legacy API response cache. Avoid importing main (and its
    # background jobs) in isolated helpers/tests.
    main = sys.modules.get("app.main")
    if main and hasattr(main, "_API_CACHE_LOCK"):
        with main._API_CACHE_LOCK:
            for key in list(main._API_CACHE):
                if key.startswith("shopify_products_brief:"):
                    main._API_CACHE.pop(key, None)


class TagRequest(BaseModel):
    store: str
    product_id: str
    tag: str


class ZeroInventoryRequest(BaseModel):
    store: str
    product_id: str
    confirmed: StrictBool = False


@router.get("/tags")
def tag_suggestions(store: str, query: str = Query(default="", max_length=255), after: str | None = None):
    try:
        label, cfg = _config(store)
        connection = _gql(cfg, TAGS_QUERY, {"after": after}).get("productTags") or {}
        next_cursor = _next_page(connection, after)
        tags = connection.get("nodes")
        if not isinstance(tags, list):
            raise ControlError("shopify_incomplete_response", "Shopify did not return tag suggestions.", 502)
        needle = query.strip().casefold()
        return {"data": {
            "store": label, "tags": [tag for tag in tags if isinstance(tag, str) and needle in tag.casefold()],
            "has_next_page": next_cursor is not None, "end_cursor": next_cursor,
        }}
    except Exception as exc:
        return _failure(exc)


@router.post("/tags")
def add_tag(body: TagRequest):
    try:
        label, cfg = _config(body.store)
        pid = _pid(body.product_id)
        tag = body.tag.strip()
        if not tag or len(tag) > 255 or "," in tag or any(ord(ch) < 32 for ch in tag):
            raise ControlError("invalid_tag", "Enter one tag, between 1 and 255 characters, without commas.")
        try:
            result = _gql(cfg, ADD_TAG_MUTATION, {"id": f"gid://shopify/Product/{pid}", "tags": [tag]}).get("tagsAdd") or {}
        finally:
            _invalidate(label, pid)
        if result.get("userErrors"):
            raise ControlError("shopify_tag_rejected", "Shopify could not add this tag.", 409, errors=result["userErrors"])
        node = result.get("node") or {}
        if node.get("id") != f"gid://shopify/Product/{pid}" or not isinstance(node.get("tags"), list):
            raise ControlError("shopify_tag_unverified", "Refresh the product to check whether Shopify added the tag.", 502, outcome_uncertain=True)
        return {"data": {"product_id": pid, "store": label, "tags": node["tags"]}}
    except Exception as exc:
        return _failure(exc)


@router.post("/tags/remove")
def remove_tag(body: TagRequest):
    try:
        label, cfg = _config(body.store)
        pid = _pid(body.product_id)
        tag = body.tag.strip()
        if not tag or len(tag) > 255 or "," in tag or any(ord(ch) < 32 for ch in tag):
            raise ControlError("invalid_tag", "Choose one valid product tag to remove.")
        try:
            result = _gql(cfg, REMOVE_TAG_MUTATION, {"id": f"gid://shopify/Product/{pid}", "tags": [tag]}).get("tagsRemove") or {}
        finally:
            _invalidate(label, pid)
        if result.get("userErrors"):
            raise ControlError("shopify_tag_rejected", "Shopify could not remove this tag. Please try again.", 409, errors=result["userErrors"])
        node = result.get("node") or {}
        if (node.get("id") != f"gid://shopify/Product/{pid}" or not isinstance(node.get("tags"), list)
                or any(str(value).casefold() == tag.casefold() for value in node["tags"])):
            raise ControlError("shopify_tag_unverified", "Refresh the product to check whether Shopify removed the tag.", 502, outcome_uncertain=True)
        return {"data": {"product_id": pid, "store": label, "tags": node["tags"]}}
    except Exception as exc:
        return _failure(exc)


def _inventory_snapshot(cfg: dict, pid: str) -> list[dict]:
    items: dict[str, dict] = {}
    cursor = None
    while True:
        product = _gql(cfg, VARIANTS_QUERY, {"id": f"gid://shopify/Product/{pid}", "after": cursor}).get("product")
        if not product:
            raise ControlError("product_not_found", "The product was not found in this Shopify store.", 404)
        connection = product.get("variants") or {}
        variants = connection.get("nodes")
        if not isinstance(variants, list):
            raise ControlError("inventory_unavailable", "Shopify did not return this product's variants.", 502)
        for variant in variants:
            item = variant.get("inventoryItem") or {}
            if not item.get("id") or item.get("tracked") is not True:
                raise ControlError("inventory_not_tracked", "All variants must have tracked inventory before setting ON HAND to zero.", 409)
            items[item["id"]] = item.get("inventoryLevels") or {}
        cursor = _next_page(connection, cursor)
        if not cursor:
            break
    if not items:
        raise ControlError("inventory_unavailable", "This product has no inventory variants.", 409)
    levels: dict[tuple[str, str], dict] = {}
    for item_id, first_page in items.items():
        cursor, item_level_count = None, 0
        connection = first_page
        while True:
            nodes = connection.get("nodes")
            if not isinstance(nodes, list):
                raise ControlError("inventory_unavailable", "Shopify did not return all inventory locations.", 502)
            for node in nodes:
                loc = (node.get("location") or {}).get("id")
                quantities = [q.get("quantity") for q in (node.get("quantities") or []) if q.get("name") == "on_hand"]
                if not loc or len(quantities) != 1 or type(quantities[0]) is not int:
                    raise ControlError("inventory_unavailable", "An inventory location has no readable ON HAND quantity.", 409)
                levels[(item_id, loc)] = {"inventoryItemId": item_id, "locationId": loc, "quantity": quantities[0]}
                item_level_count += 1
            cursor = _next_page(connection, cursor)
            if not cursor:
                break
            item = _gql(cfg, LEVELS_QUERY, {"id": item_id, "after": cursor}).get("inventoryItem") or {}
            connection = item.get("inventoryLevels") or {}
        if not item_level_count:
            raise ControlError("inventory_location_missing", "A product variant has no inventory location. No inventory was changed.", 409)
    return list(levels.values())


def _zero_inventory(body: ZeroInventoryRequest) -> dict:
    if body.confirmed is not True:
        raise ControlError("confirmation_required", "Confirm that ON HAND inventory should be set to zero for every variant and location.")
    label, cfg = _config(body.store)
    pid = _pid(body.product_id)
    levels = _inventory_snapshot(cfg, pid)
    pending = [level for level in levels if level["quantity"] != 0]
    progress = {"product_id": pid, "store": label, "updated_levels": 0, "total_levels": len(levels), "already_zero_levels": len(levels) - len(pending)}
    if not pending:
        _invalidate(label, pid)
        return progress
    schema = _gql(cfg, CAPABILITIES_QUERY, {})
    fields = {field["name"] for field in (schema.get("__type") or {}).get("inputFields") or []}
    compare = "changeFromQuantity" if "changeFromQuantity" in fields else "compareQuantity" if "compareQuantity" in fields else None
    if compare is None:
        raise ControlError("inventory_compare_unavailable", "This Shopify API does not support the required inventory concurrency check.", 502)
    idempotent = any(d.get("name") == "idempotent" for d in (schema.get("__schema") or {}).get("directives") or [])
    mutation = SET_QUANTITIES_IDEMPOTENT_MUTATION if idempotent else SET_QUANTITIES_MUTATION
    operation_id = str(uuid4())
    try:
        for offset in range(0, len(pending), 250):
            batch = pending[offset:offset + 250]
            variables = {"input": {
                "name": "on_hand", "reason": "correction",
                "referenceDocumentUri": f"ptos://product-controls/{pid}/{operation_id}",
                "quantities": [{"inventoryItemId": level["inventoryItemId"], "locationId": level["locationId"], "quantity": 0, compare: level["quantity"]} for level in batch],
            }}
            if idempotent:
                variables["key"] = f"{operation_id}-{offset}"
            try:
                result = _gql(cfg, mutation, variables).get("inventorySetQuantities") or {}
            except Exception as exc:
                raise ControlError("inventory_update_uncertain", "Shopify did not confirm the inventory update. Refresh inventory before trying again.", 502, **progress, outcome_uncertain=True) from exc
            if result.get("userErrors"):
                raise ControlError("inventory_update_rejected", "Shopify rejected an inventory batch. Refresh inventory; quantities or permissions may have changed.", 409, **progress, errors=result["userErrors"])
            if not result.get("inventoryAdjustmentGroup"):
                raise ControlError("inventory_update_uncertain", "Shopify did not confirm the inventory update. Refresh inventory before trying again.", 502, **progress, outcome_uncertain=True)
            progress["updated_levels"] += len(batch)
        try:
            remaining = _inventory_snapshot(cfg, pid)
        except Exception as exc:
            raise ControlError("inventory_verification_failed", "Inventory updates were accepted, but could not be verified. Refresh inventory.", 502, **progress, outcome_uncertain=True) from exc
        if any(level["quantity"] != 0 for level in remaining):
            raise ControlError("inventory_changed_during_update", "Inventory changed while the update was being completed. Refresh inventory before trying again.", 409, **progress)
        return progress
    finally:
        _invalidate(label, pid)


@router.post("/inventory-zero")
def zero_inventory(body: ZeroInventoryRequest):
    try:
        return {"data": _zero_inventory(body)}
    except Exception as exc:
        return _failure(exc)
