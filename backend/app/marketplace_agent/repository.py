from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import desc

from app import db
from app.marketplace_agent.models import MarketplaceAgentEvent, MarketplaceAgentListing

CONFIG_KEY = "marketplace_agent_config_v1"

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "publish_mode": "assisted",  # assisted (hybrid review) | auto
    "copy_language": "darija",   # darija | fusha | french
    "default_city": "Casablanca",
    "default_category": "Baby & children",
    "default_condition": "New",
    "minimum_inventory": 1,
    "daily_listing_cap": 5,
    "rotation_days": 14,
    "brand_promises": "التوصيل لجميع مدن المغرب والدفع عند الاستلام.",
    "brand_notes": "",
    "model": "gpt-4.1-mini",
    "chattbase_base_url": "",
    "chattbase_workspace": "",
    "chattbase_agent_key": "",
    "chattbase_webhook_secret": "",
    "default_profile_id": "",
}


def utcnow() -> datetime:
    return datetime.utcnow()


def canonical_store(store: str | None) -> str:
    value = (store or "").strip().lower()
    if value == "nouralibas":
        return "irrakids"
    return value or "irrakids"


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def loads(value: str | None, fallback: Any = None) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except Exception:
        return fallback


def iso(value: datetime | None) -> str | None:
    return f"{value.isoformat()}Z" if value else None


def get_config(store: str | None, *, include_secrets: bool = False) -> dict[str, Any]:
    canon = canonical_store(store)
    stored = db.get_app_setting(canon, CONFIG_KEY)
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(stored, dict):
        cfg.update(stored)
    if not cfg.get("chattbase_workspace"):
        cfg["chattbase_workspace"] = canon
    cfg["minimum_inventory"] = max(1, min(1000, int(cfg.get("minimum_inventory") or 1)))
    cfg["daily_listing_cap"] = max(1, min(30, int(cfg.get("daily_listing_cap") or 5)))
    cfg["rotation_days"] = max(1, min(90, int(cfg.get("rotation_days") or 14)))
    if cfg.get("publish_mode") not in ("assisted", "auto"):
        cfg["publish_mode"] = "assisted"
    if cfg.get("copy_language") not in ("darija", "fusha", "french"):
        cfg["copy_language"] = "darija"
    if not include_secrets:
        out = dict(cfg)
        out["has_chattbase_agent_key"] = bool(cfg.get("chattbase_agent_key"))
        out["has_chattbase_webhook_secret"] = bool(cfg.get("chattbase_webhook_secret"))
        out.pop("chattbase_agent_key", None)
        out.pop("chattbase_webhook_secret", None)
        return out
    return cfg


def save_config(store: str | None, patch: dict[str, Any]) -> dict[str, Any]:
    canon = canonical_store(store)
    current = get_config(canon, include_secrets=True)
    for key, value in (patch or {}).items():
        if key not in DEFAULT_CONFIG:
            continue
        if key in ("chattbase_agent_key", "chattbase_webhook_secret"):
            val = str(value or "").strip()
            if val:
                current[key] = val
            continue
        if key == "chattbase_base_url":
            current[key] = str(value or "").strip().rstrip("/")
            continue
        current[key] = value
    if patch.get("clear_chattbase_agent_key"):
        current["chattbase_agent_key"] = ""
    if patch.get("clear_chattbase_webhook_secret"):
        current["chattbase_webhook_secret"] = ""
    db.set_app_setting(canon, CONFIG_KEY, current)
    return get_config(canon, include_secrets=False)


def serialize_listing(row: MarketplaceAgentListing) -> dict[str, Any]:
    return {
        "id": row.id,
        "store": row.store,
        "status": row.status,
        "shopify_product_id": row.shopify_product_id,
        "shopify_handle": row.shopify_handle or "",
        "product": loads(row.product_json, {}),
        "title": row.title,
        "price_mad": float(row.price_mad or 0),
        "category": row.category,
        "condition": row.condition,
        "location": row.location,
        "description": row.description,
        "images": loads(row.images_json, []),
        "tags": loads(row.tags_json, []),
        "strategy": loads(row.strategy_json, {}),
        "target_profile_id": row.target_profile_id or "",
        "publish_mode": row.publish_mode,
        "chattbase_listing_id": row.chattbase_listing_id or "",
        "fb_listing_id": row.fb_listing_id or "",
        "fb_listing_url": row.fb_listing_url or "",
        "error": loads(row.error_json, None),
        "published_at": iso(row.published_at),
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
    }


def create_listing(store: str, data: dict[str, Any]) -> dict[str, Any]:
    canon = canonical_store(store)
    now = utcnow()
    row = MarketplaceAgentListing(
        id=f"mpa_{uuid4().hex[:14]}",
        store=canon,
        status=str(data.get("status") or "draft"),
        shopify_product_id=str(data.get("shopify_product_id") or ""),
        shopify_handle=str(data.get("shopify_handle") or ""),
        product_json=dumps(data.get("product") or {}),
        title=str(data.get("title") or "Untitled Product")[:150],
        price_mad=float(data.get("price_mad") or 0),
        category=str(data.get("category") or "Clothing & Shoes")[:120],
        condition=str(data.get("condition") or "New")[:60],
        location=str(data.get("location") or "Casablanca")[:100],
        description=str(data.get("description") or "")[:5000],
        images_json=dumps(data.get("images") or []),
        tags_json=dumps(data.get("tags") or []),
        strategy_json=dumps(data.get("strategy") or {}),
        target_profile_id=str(data.get("target_profile_id") or ""),
        publish_mode="auto" if data.get("publish_mode") == "auto" else "assisted",
        chattbase_listing_id=str(data.get("chattbase_listing_id") or ""),
        fb_listing_id=str(data.get("fb_listing_id") or ""),
        fb_listing_url=str(data.get("fb_listing_url") or ""),
        error_json=dumps(data["error"]) if data.get("error") else None,
        created_at=now,
        updated_at=now,
    )
    with db.SessionLocal() as session:
        session.add(row)
        session.commit()
        session.refresh(row)
        return serialize_listing(row)


def get_listing(store: str, listing_id: str) -> dict[str, Any] | None:
    canon = canonical_store(store)
    with db.SessionLocal() as session:
        row = session.query(MarketplaceAgentListing).filter_by(id=listing_id, store=canon).first()
        return serialize_listing(row) if row else None


def list_listings(store: str, *, limit: int = 80) -> list[dict[str, Any]]:
    canon = canonical_store(store)
    with db.SessionLocal() as session:
        rows = (
            session.query(MarketplaceAgentListing)
            .filter_by(store=canon)
            .order_by(desc(MarketplaceAgentListing.updated_at))
            .limit(max(1, min(200, int(limit or 80))))
            .all()
        )
        return [serialize_listing(r) for r in rows]


def update_listing(store: str, listing_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    canon = canonical_store(store)
    with db.SessionLocal() as session:
        row = session.query(MarketplaceAgentListing).filter_by(id=listing_id, store=canon).first()
        if not row:
            return None
        for field in (
            "status", "title", "category", "condition", "location", "description",
            "target_profile_id", "publish_mode", "chattbase_listing_id", "fb_listing_id", "fb_listing_url",
        ):
            if field in patch and patch[field] is not None:
                setattr(row, field, str(patch[field]).strip())
        if "price_mad" in patch and patch["price_mad"] is not None:
            row.price_mad = float(patch["price_mad"])
        if "images" in patch and isinstance(patch["images"], list):
            row.images_json = dumps(patch["images"])
        if "tags" in patch and isinstance(patch["tags"], list):
            row.tags_json = dumps(patch["tags"])
        if "error" in patch:
            row.error_json = dumps(patch["error"]) if patch["error"] else None
        if patch.get("status") == "published" and not row.published_at:
            row.published_at = utcnow()
        row.updated_at = utcnow()
        session.commit()
        session.refresh(row)
        return serialize_listing(row)


def update_listing_by_external_or_chattbase(
    store: str,
    *,
    external_ref: str = "",
    chattbase_listing_id: str = "",
    patch: dict[str, Any],
) -> dict[str, Any] | None:
    canon = canonical_store(store)
    with db.SessionLocal() as session:
        row = None
        if external_ref:
            row = session.query(MarketplaceAgentListing).filter_by(id=external_ref, store=canon).first()
        if not row and chattbase_listing_id:
            row = session.query(MarketplaceAgentListing).filter_by(chattbase_listing_id=chattbase_listing_id, store=canon).first()
        if not row:
            return None
        for field in ("status", "fb_listing_id", "fb_listing_url", "chattbase_listing_id"):
            if field in patch and patch[field] is not None:
                setattr(row, field, str(patch[field]).strip())
        if "error" in patch:
            row.error_json = dumps(patch["error"]) if patch["error"] else None
        if patch.get("status") == "published" and not row.published_at:
            row.published_at = utcnow()
        row.updated_at = utcnow()
        session.commit()
        session.refresh(row)
        return serialize_listing(row)


def recent_product_ids(store: str, days: int = 14) -> set[str]:
    canon = canonical_store(store)
    cutoff = utcnow() - timedelta(days=max(1, int(days or 14)))
    with db.SessionLocal() as session:
        rows = (
            session.query(MarketplaceAgentListing.shopify_product_id)
            .filter(
                MarketplaceAgentListing.store == canon,
                MarketplaceAgentListing.status != "rejected",
                MarketplaceAgentListing.created_at >= cutoff,
            )
            .all()
        )
        return {str(r[0]) for r in rows if r and r[0]}


def record_event(store: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    canon = canonical_store(store)
    row = MarketplaceAgentEvent(
        id=f"mpe_{uuid4().hex[:14]}",
        store=canon,
        event_type=str(event_type or "unknown")[:80],
        payload_json=dumps(payload or {}),
        created_at=utcnow(),
    )
    with db.SessionLocal() as session:
        session.add(row)
        session.commit()
        session.refresh(row)
        return {
            "id": row.id,
            "store": row.store,
            "event_type": row.event_type,
            "payload": loads(row.payload_json, {}),
            "created_at": iso(row.created_at),
        }


def list_events(store: str, *, limit: int = 30) -> list[dict[str, Any]]:
    canon = canonical_store(store)
    with db.SessionLocal() as session:
        rows = (
            session.query(MarketplaceAgentEvent)
            .filter_by(store=canon)
            .order_by(desc(MarketplaceAgentEvent.created_at))
            .limit(max(1, min(100, int(limit or 30))))
            .all()
        )
        return [
            {
                "id": r.id,
                "store": r.store,
                "event_type": r.event_type,
                "payload": loads(r.payload_json, {}),
                "created_at": iso(r.created_at),
            }
            for r in rows
        ]
