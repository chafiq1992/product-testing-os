"""Operator-only Shopify unit-cost entry and explicit Profit Mode backfill.

Product IDs are looked up only in the requested store; titles are never matched.
The global auth gate protects this router. No Sendo/vendor routes are opened.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import threading
import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app import db, product_owners
from app.integrations import shopify_client as shopify

router = APIRouter(prefix="/api/product-costs", tags=["product-costs"])
STORES = {"irrakids", "irranova"}
OWNER_CODES = {"chafiq": "CHF", "nour": "NR", "adil": "AD"}
_locks: dict[str, threading.RLock] = {s: threading.RLock() for s in STORES}

_FIELDS = """
id title handle status vendor featuredImage { url }
variants(first: 20) {
  nodes { id title sku inventoryItem { id unitCost { amount currencyCode } } }
  pageInfo { hasNextPage endCursor }
}
"""
CATALOG = "query CostCatalog($after: String) { shop { currencyCode } products(first: 10, after: $after, sortKey: ID, reverse: true) { nodes { " + _FIELDS + " } pageInfo { hasNextPage endCursor } } }"
PRODUCT = "query CostProduct($id: ID!) { shop { currencyCode } product(id: $id) { " + _FIELDS + " } }"
MORE_VARIANTS = """
query CostVariants($id: ID!, $after: String) {
  product(id: $id) { variants(first: 100, after: $after) {
    nodes { id title sku inventoryItem { id unitCost { amount currencyCode } } }
    pageInfo { hasNextPage endCursor }
  } }
}
"""
UPDATE_COSTS = """
mutation SaveUnitCosts($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $productId, variants: $variants, allowPartialUpdates: false) {
    productVariants { id inventoryItem { id unitCost { amount currencyCode } } }
    userErrors { field message }
  }
}
"""
UPDATE_VENDOR = """
mutation SaveCostVendor($input: ProductInput!) {
  productUpdate(input: $input) { product { id vendor } userErrors { field message } }
}
"""
IDENTITIES = "query CostIdentity($ids: [ID!]!) { nodes(ids: $ids) { ... on Product { id } } }"
READ_COSTS = "query LiveProductCosts($ids: [ID!]!) { shop { currencyCode } nodes(ids: $ids) { ... on Product { " + _FIELDS + " } } }"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _store(store):
    if store not in STORES:
        raise ValueError("Choose Irrakids or Irranova")
    # Named-store credentials must exist; never permit default-store fallback.
    oauth = db.get_app_setting(store, "shopify_oauth") or {}
    import os
    token = os.getenv(f"SHOPIFY_ACCESS_TOKEN_{store.upper()}") or oauth.get("access_token")
    domain = os.getenv(f"SHOPIFY_SHOP_DOMAIN_{store.upper()}") or oauth.get("shop")
    if not (token and domain):
        raise ValueError(f"No store-specific Shopify connection for {store}")
    if shopify._normalize_shop_domain(domain).lower() != shopify._get_store_config(store)["SHOP"].lower():
        raise ValueError("Shopify store connection mismatch")
    return store


def _amount(value):
    try:
        cost = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Enter a positive unit cost in MAD")
    if not cost.is_finite() or cost <= 0 or cost > Decimal("99999999.99") or cost != cost.quantize(Decimal("0.01")):
        raise ValueError("Enter a positive unit cost with at most two decimal places")
    return cost


def _currency(data):
    currency = (data.get("shop") or {}).get("currencyCode")
    if currency != "MAD":
        raise ValueError(f"Store currency is {currency}; Profit Mode costs are MAD. No update made.")
    return currency


def _complete(store, node):
    connection = node.get("variants") or {}
    variants = list(connection.get("nodes") or [])
    seen = set()
    while (connection.get("pageInfo") or {}).get("hasNextPage"):
        after = connection["pageInfo"].get("endCursor")
        if not after or after in seen:
            raise RuntimeError("Incomplete variant pagination")
        seen.add(after)
        page = shopify._gql_store(store, MORE_VARIANTS, {"id": node["id"], "after": after}) or {}
        connection = (page.get("product") or {}).get("variants") or {}
        if not connection:
            raise RuntimeError("Product disappeared during variant pagination")
        variants.extend(connection.get("nodes") or [])
    node["variants"] = {"nodes": variants}
    return node


def _cost(variant):
    unit = (variant.get("inventoryItem") or {}).get("unitCost")
    if unit is None:
        return None
    return float(unit["amount"])


def _missing(variant):
    cost = _cost(variant)
    return cost is None or cost <= 0


def _present(node):
    variants = node["variants"]["nodes"]
    return {"id": node["id"].rsplit("/", 1)[-1], "title": node["title"], "handle": node.get("handle"),
            "status": node.get("status"), "image": (node.get("featuredImage") or {}).get("url"),
            "vendor": node.get("vendor", ""), "has_missing_cost": any(_missing(v) for v in variants),
            "missing_count": sum(_missing(v) for v in variants),
            "variants": [{"id": v["id"], "title": v["title"], "sku": v.get("sku"), "cost": _cost(v)} for v in variants]}


def _owners_for_products(nodes):
    ids = [node["id"] for node in nodes]
    records = product_owners.load_records(ids)
    legacy = product_owners._legacy_owners([pid for pid in ids if "owner" not in records.get(pid, {})])
    for node in nodes:
        pid = node["id"]
        record = records.get(pid, {})
        saved = product_owners.normalize_owner(record.get("owner")) if "owner" in record else legacy.get(pid, "")
        node["owner"] = saved or product_owners.owner_from_vendor(node.get("vendor"))
    return nodes


def catalog(store, after=None, owner="all"):
    if owner not in ("all", "unassigned", *OWNER_CODES):
        raise ValueError("Choose All, Chafiq, Nour, Adil or Unassigned")
    _store(store)
    data = shopify._gql_store(store, CATALOG, {"after": after}) or {}
    currency = _currency(data)
    products = data.get("products") or {}
    nodes = _owners_for_products([_present(_complete(store, n)) for n in products.get("nodes") or []])
    scanned_count = len(nodes)
    if owner != "all":
        nodes = [node for node in nodes if node["owner"] == ("" if owner == "unassigned" else owner)]
    page = products.get("pageInfo") or {}
    return {"products": nodes, "next_cursor": page.get("endCursor") if page.get("hasNextPage") else None, "currency": currency, "scanned_count": scanned_count}


def _product(store, pid):
    if not str(pid).isdigit():
        raise ValueError("A numeric Shopify product ID is required")
    data = shopify._gql_store(store, PRODUCT, {"id": f"gid://shopify/Product/{pid}"}) or {}
    _currency(data)
    if not data.get("product"):
        raise ValueError(f"Product {pid} does not exist in {store}; skipped")
    return _complete(store, data["product"])


def profit_store(store):
    label = str(store or "").strip().lower()
    return "irrakids" if label == "nouralibas" else label


def _cost_summary(store, node):
    variants = node["variants"]["nodes"]
    values = [_cost(v) for v in variants]
    known = sorted({value for value in values if value is not None})
    missing = sum(value is None for value in values)
    status = "missing" if not known else "mixed" if len(known) > 1 else "incomplete" if missing else "uniform"
    return {"product_id": node["id"].rsplit("/", 1)[-1], "store": store,
            "product_cost": known[0] if status == "uniform" else None,
            "status": status, "variant_count": len(variants), "missing_variants": missing,
            "unit_costs": known, "source": "shopify"}


def read_costs(store, product_ids):
    """Read live Shopify inventory costs, including products absent from local costs."""
    store = _store(profit_store(store))
    ids = list(dict.fromkeys(str(pid).strip() for pid in product_ids))
    if len(ids) > 200 or any(not pid.isdigit() or len(pid) > 20 for pid in ids):
        raise ValueError("Provide at most 200 numeric Shopify product IDs")
    result = {"data": {}, "errors": []}
    for offset in range(0, len(ids), 10):
        chunk = ids[offset:offset + 10]
        try:
            data = shopify._gql_store(store, READ_COSTS, {"ids": [f"gid://shopify/Product/{pid}" for pid in chunk]}) or {}
            _currency(data)
            if "nodes" not in data:
                raise RuntimeError("Shopify did not return product costs")
        except Exception as exc:
            result["errors"].extend({"product_id": pid, "error": str(exc)} for pid in chunk)
            continue
        for node in data["nodes"]:
            if not node:
                continue
            pid = node["id"].rsplit("/", 1)[-1]
            if pid not in chunk:
                continue
            try:
                result["data"][pid] = _cost_summary(store, _complete(store, node))
            except Exception as exc:
                result["errors"].append({"product_id": pid, "error": str(exc)})
    return result


def get_profit_costs(store, product_id, local):
    """Shopify owns product cost; the app keeps its separate service/delivery fee."""
    costs = dict(local) if isinstance(local, dict) else {}
    label = profit_store(store)
    if label not in STORES:
        return costs
    response = read_costs(label, [product_id])
    record = response["data"].get(product_id)
    if record is None:
        error = next((item["error"] for item in response["errors"] if item["product_id"] == product_id), "Product not found in this Shopify store")
        raise ValueError(f"Cannot load Shopify cost for {product_id}: {error}")
    if record["status"] != "uniform":
        raise ValueError(f"Shopify cost is {record['status']} for product {product_id}; enter one cost for all variants before calculating profit")
    costs.update(product_cost=record["product_cost"], product_cost_source="shopify")
    return costs


def refresh_profit_snapshot(store, snapshot):
    """Refresh costs and math while retaining cached order/Meta totals."""
    if profit_store(store) not in STORES:
        return snapshot
    from copy import deepcopy
    result = deepcopy(snapshot or {})
    pid = str(result.get("product_id") or (result.get("product") or {}).get("id") or "")
    if not pid.isdigit():
        raise ValueError("A matched Shopify product is required to calculate profit")
    local = db.get_app_setting(store, f"profit_costs:{pid}") or {}
    costs = get_profit_costs(store, pid, local)
    unit = float(costs["product_cost"])
    service = float(costs.get("service_delivery_cost") or 0)
    result["costs"] = {**(result.get("costs") or {}), **costs, "service_delivery_cost": service}
    for row in result.get("campaigns") or []:
        row.update(product_cost=unit, service_delivery_cost=service,
                   net_profit_mad=round((float(row.get("product_price_mad") or 0) - unit - service) * float(row.get("paid_orders_total") or 0) - float(row.get("spend_mad") or 0), 2))
    if "profit_per_paid_order_mad" in result:
        price = float((result.get("product") or {}).get("price_mad") or 0)
        paid = float((result.get("shopify") or {}).get("paid_orders_total") or 0)
        result["profit_per_paid_order_mad"] = round(price - unit - service, 2)
        result["net_profit_mad"] = round((price - unit - service) * paid - float(result.get("spend_mad") or 0), 2)
    result["product_cost_checked_at"] = _now()
    return result


def _check_result(data, key):
    result = (data or {}).get(key)
    if not result:
        raise RuntimeError("Shopify did not return an update result")
    if result.get("userErrors"):
        raise RuntimeError("; ".join(e["message"] for e in result["userErrors"]))
    return result


def _vendor(value):
    if value is None:
        return None
    if len(value) > 255 or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Vendor ID must be at most 255 characters without control characters")
    value = value.strip()
    if not value:
        return None
    owner = product_owners.normalize_owner(value) or product_owners.owner_from_vendor(value)
    return OWNER_CODES.get(owner, value)


def _persist_vendor_owner(product_id, vendor):
    # Record manual choices so later owner filtering/backfills agree with Shopify.
    with product_owners._write_lock:
        record = product_owners.load_records([product_id]).get(product_id, {})
        owner = product_owners.owner_from_vendor(vendor)
        now = _now()
        db.set_app_setting(None, product_owners.owner_key(product_id), {
            **record, "owner": owner, "owner_updated_at": now, "vendor": vendor,
            "vendor_owner": owner, "vendor_checked_at": now,
        })
    with product_owners._cache_lock:
        for key in list(product_owners._vendor_cache):
            if key[1] == product_id:
                product_owners._vendor_cache.pop(key, None)


def save_cost(store, product_id, product_cost, missing_only=True, vendor=None, save_profit=True, save_owner=False):
    _store(store)
    cost = _amount(product_cost)
    vendor = _vendor(vendor)
    with _locks[store]:
        node = _product(store, product_id)
        variants = node["variants"]["nodes"]
        if not variants:
            raise ValueError("Product has no variants")
        selected = [v for v in variants if (_missing(v) if missing_only else (_cost(v) is None or Decimal(str(_cost(v))) != cost))]
        audit_id = uuid.uuid4().hex
        audit_key = f"product_cost_update:{audit_id}"
        before = {"product_id": product_id, "at": _now(), "cost": str(cost), "missing_only": missing_only,
                  "before": _present(node), "vendor_after": vendor, "status": "started"}
        db.set_app_setting(store, audit_key, before)
        try:
            for offset in range(0, len(selected), 100):
                chunk = selected[offset:offset + 100]
                variables = {"productId": node["id"], "variants": [{"id": v["id"], "inventoryItem": {"cost": str(cost)}} for v in chunk]}
                result = _check_result(shopify._gql_store(store, UPDATE_COSTS, variables), "productVariantsBulkUpdate")
                returned = {v["id"]: v for v in result.get("productVariants") or []}
                if any(v["id"] not in returned or Decimal(str(_cost(returned[v["id"]]))) != cost for v in chunk):
                    raise RuntimeError("Shopify did not confirm every variant cost; retry to finish")
            vendor_updated = False
            if vendor and node.get("vendor") != vendor:
                result = _check_result(shopify._gql_store(store, UPDATE_VENDOR, {"input": {"id": node["id"], "vendor": vendor}}), "productUpdate")
                if (result.get("product") or {}).get("vendor") != vendor:
                    raise RuntimeError("Shopify did not confirm the vendor")
                vendor_updated = True
            if save_owner and vendor:
                _persist_vendor_owner(product_id, vendor)
            # A mixed-cost product must not acquire a misleading uniform Profit cost.
            uniform = all(v in selected or (_cost(v) is not None and Decimal(str(_cost(v))) == cost) for v in variants)
            if save_profit and uniform:
                db.set_profit_costs(store, product_id, {"product_cost": float(cost)})
            result = {"product_id": product_id, "updated_variants": len(selected), "product_cost": float(cost),
                      "vendor_updated": vendor_updated, "vendor_saved": bool(vendor), "vendor": vendor,
                      "profit_cost_saved": bool(save_profit and uniform), "audit_id": audit_id}
            db.set_app_setting(store, audit_key, {**before, "status": "verified", "result": result, "completed_at": _now()})
            return result
        except Exception as exc:
            db.set_app_setting(store, audit_key, {**before, "status": "failed", "error": str(exc), "completed_at": _now()})
            raise


def _cost_timestamps():
    """Latest saved record timestamp; older Profit records lack field-level history."""
    with db.SessionLocal() as session:
        rows = session.query(db.AppSetting).filter(db.AppSetting.store.in_(sorted(STORES)), db.AppSetting.key.like("profit_costs:%")).all()
        return {(row.store, row.key.split(":", 1)[1]): (row.updated_at.replace(tzinfo=timezone.utc) if row.updated_at.tzinfo is None else row.updated_at).timestamp()
                for row in rows if row.updated_at}


def sync_saved(store, dry_run=True, include_vendors=False):
    _store(store)
    # Empty and zero records can be created by clearing a field: exclude them.
    sources = {}
    for source_store in sorted(STORES):
        for pid, record in db.list_profit_costs(source_store).items():
            if not str(pid).isdigit():
                continue
            try:
                sources.setdefault(pid, {})[source_store] = _amount(record.get("product_cost"))
            except ValueError:
                continue
    # Older multi-store screens could persist a product's cost under the other
    # selected store. Resolve ownership by the real Shopify ID in this shop.
    owned = set()
    ids = list(sources)
    for offset in range(0, len(ids), 100):
        data = shopify._gql_store(store, IDENTITIES, {"ids": [f"gid://shopify/Product/{pid}" for pid in ids[offset:offset + 100]]}) or {}
        if "nodes" not in data:
            raise RuntimeError("Shopify did not confirm product identities")
        owned.update(n["id"].rsplit("/", 1)[-1] for n in data["nodes"] if n and n.get("id"))
    timestamps = _cost_timestamps()
    costs, chosen_sources, conflicts = {}, {}, []
    for pid, values in sources.items():
        if pid not in owned:
            continue
        ordered = sorted(values, key=lambda st: timestamps.get((st, pid), 0), reverse=True)
        newest = ordered[0]
        if len(set(values.values())) > 1 and (any(not timestamps.get((st, pid)) for st in values) or timestamps.get((newest, pid)) == timestamps.get((ordered[1], pid))):
            conflicts.append({"product_id": pid, "error": "Cannot determine the latest saved cost: missing or tied timestamps"})
            continue
        costs[pid], chosen_sources[pid] = values[newest], newest
    records = product_owners.load_records(list(costs)) if include_vendors else {}
    legacy = product_owners._legacy_owners([pid for pid in costs if "owner" not in records.get(pid, {})]) if include_vendors else {}
    report = {"eligible": len(costs), "updated": 0, "unchanged": 0, "errors": conflicts, "vendor_conflicts": [], "products": [], "dry_run": dry_run}
    with _locks[store]:
        for pid, cost in costs.items():
            try:
                node = _product(store, pid)
                saved = product_owners.normalize_owner(records[pid].get("owner")) if "owner" in records.get(pid, {}) else legacy.get(pid, "")
                # Explicit user choice: saved Ads Manager assignment owns vendor backfill.
                vendor = OWNER_CODES.get(saved) if include_vendors else None
                item = {"product_id": pid, "title": node["title"], "cost": str(cost), "source_stores": list(sources[pid]), "chosen_source_store": chosen_sources[pid], "source_saved_at": timestamps.get((chosen_sources[pid], pid)), "vendor_before": node.get("vendor"), "vendor_after": vendor,
                        "variant_count": len(node["variants"]["nodes"])}
                changed = any(_cost(v) is None or Decimal(str(_cost(v))) != cost for v in node["variants"]["nodes"]) or bool(vendor and vendor != node.get("vendor"))
                if not dry_run and changed:
                    item["result"] = save_cost(store, pid, cost, missing_only=False, vendor=vendor, save_profit=False)
                report["updated" if changed else "unchanged"] += 1
                report["products"].append(item)
            except Exception as exc:
                report["errors"].append({"product_id": pid, "error": str(exc)})
        db.set_app_setting(store, "product_cost_sync:last", {**report, "at": _now()})
    return report


class SaveRequest(BaseModel):
    store: str
    product_id: str = Field(pattern=r"^\d{1,20}$")
    product_cost: Decimal
    missing_only: bool = True
    vendor: str | None = Field(default=None, max_length=255)


class SyncRequest(BaseModel):
    store: str
    dry_run: bool = True
    include_vendors: bool = False


class ReadRequest(BaseModel):
    store: str
    product_ids: list[str] = Field(default_factory=list, max_length=200)


@router.post("/read")
async def api_read(req: ReadRequest):
    try:
        return await run_in_threadpool(read_costs, req.store, req.product_ids)
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/catalog")
async def api_catalog(store: str, after: str | None = None, owner: str = "all"):
    try:
        return {"data": await run_in_threadpool(catalog, store, after, owner)}
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/save")
async def api_save(req: SaveRequest):
    # Public tool only fills missing values, never overwrite an existing variant cost.
    if not req.missing_only:
        raise HTTPException(400, "The cost-entry tool only fills missing variant costs")
    try:
        return {"data": await run_in_threadpool(save_cost, req.store, req.product_id, req.product_cost, True, req.vendor, True, True)}
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/sync")
async def api_sync(req: SyncRequest):
    try:
        return {"data": await run_in_threadpool(sync_saved, req.store, req.dry_run, req.include_vendors)}
    except Exception as exc:
        raise HTTPException(400, str(exc)) from exc
