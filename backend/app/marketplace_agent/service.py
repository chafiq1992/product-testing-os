from __future__ import annotations

import json
import logging
import os
from typing import Any

import requests

from app.marketplace_agent import chattbase_client, repository as repo
from app.social_agent import shopify as social_shopify

log = logging.getLogger(__name__)


def _available_sizes(product: dict[str, Any]) -> list[str]:
    sizes: list[str] = []
    for variant in product.get("variants") or []:
        if not isinstance(variant, dict):
            continue
        if not variant.get("available_for_sale", True):
            continue
        qty = int(variant.get("inventory_quantity") or 0)
        if qty <= 0:
            continue
        title = str(variant.get("title") or "").strip()
        if title and title.lower() != "default title" and title not in sizes:
            sizes.append(title)
    return sizes[:14]


def _deterministic_listing_copy(product: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Catalog-grounded Marketplace copy fallback (never invents price/stock)."""
    raw_title = str(product.get("title") or "منتج جديد").strip()
    price = float(product.get("price") or 0)
    price_int = int(round(price))
    sizes = _available_sizes(product)
    city = str(cfg.get("default_city") or "Casablanca").strip()
    promises = str(cfg.get("brand_promises") or "").strip()
    lang = str(cfg.get("copy_language") or "darija").lower()
    desc_src = str(product.get("description") or "").strip()[:360]

    if lang == "french":
        title = f"{raw_title} - Neuf ({price_int} DH)"[:100]
        lines = [
            f"✨ {raw_title}",
            f"💰 Prix : {price_int} DH",
            f"📍 Ville : {city} (livraison partout au Maroc)",
        ]
        if sizes:
            lines.append("📏 Tailles disponibles : " + " / ".join(sizes))
        if desc_src:
            lines.append(desc_src)
        if promises:
            lines.append(promises)
        lines.append("📩 Envoyez-nous un message sur Marketplace pour commander.")
    elif lang == "fusha":
        title = f"{raw_title} - جديد ({price_int} درهم)"[:100]
        lines = [
            f"✨ {raw_title}",
            f"💰 السعر: {price_int} درهم",
            f"📍 المدينة: {city}",
        ]
        if sizes:
            lines.append("📏 المقاسات المتوفرة: " + " / ".join(sizes))
        if desc_src:
            lines.append(desc_src)
        if promises:
            lines.append(promises)
        lines.append("📩 تواصل معنا عبر الرسائل للطلب وتأكيد المقاس والمدينة.")
    else:
        title = f"{raw_title} - جديد ({price_int} DH)"[:100]
        lines = [
            f"✨ {raw_title}",
            f"💰 الثمن: {price_int} درهم",
            f"📍 متوفر من {city}",
        ]
        if sizes:
            lines.append("📏 المقاسات لي كاينين: " + " / ".join(sizes))
        if desc_src:
            lines.append(desc_src)
        if promises:
            lines.append(promises)
        lines.append("📩 صيفط لينا ميساج هنا فالماركت بلايص باش تأكد المقاس والمدينة ديالك.")

    return {
        "title": title,
        "description": "\n".join(lines).strip(),
        "tags": [t for t in (product.get("tags") or [])[:8] if isinstance(t, str)],
        "strategy": {
            "provider": "deterministic",
            "copy_language": lang,
            "rationale_en": "Generated directly from verified Shopify catalog fields (title, price, in-stock variants).",
        },
    }


def _generate_listing_copy(product: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    api_key = str(os.getenv("SOCIAL_AGENT_OPENAI_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
    if not api_key:
        return _deterministic_listing_copy(product, cfg)

    sizes = _available_sizes(product)
    lang = str(cfg.get("copy_language") or "darija")
    model = str(cfg.get("model") or "gpt-4.1-mini").strip()
    price = float(product.get("price") or 0)
    compare_at = product.get("compare_at_price")

    system_prompt = (
        "You are an expert Moroccan Facebook Marketplace listing copywriter. "
        "Write an attractive, trustworthy Marketplace listing strictly grounded in the Shopify product facts. "
        "NEVER invent a price, discount, fabric, size, or guarantee not present in the facts. "
        "NEVER include calendar years (like 2023, 2024, 2025) in the title or description. "
        "Always use Western numerals (0-9). "
        "Return strict JSON: {\"title\": string (max 95 chars), \"description\": string (max 1500 chars), "
        "\"tags\": string[] (8 to 15 short, high-intent Marketplace search tags in Darija/Arabic/French without #), "
        "\"rationale_en\": string}."
    )
    facts = {
        "title": product.get("title"),
        "price_mad": price,
        "compare_at_price_mad": compare_at,
        "available_sizes": sizes,
        "total_inventory": product.get("inventory"),
        "product_type": product.get("product_type"),
        "description_excerpt": str(product.get("description") or "")[:600],
        "city": cfg.get("default_city") or "Casablanca",
        "copy_language": lang,
        "approved_brand_promises": cfg.get("brand_promises") or "",
        "brand_notes": cfg.get("brand_notes") or "",
    }
    try:
        resp = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "temperature": 0.4,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(facts, ensure_ascii=False)},
                ],
            },
            timeout=30,
        )
        resp.raise_for_status()
        parsed = json.loads(resp.json()["choices"][0]["message"]["content"])
        title = str(parsed.get("title") or "").strip()[:100]
        description = str(parsed.get("description") or "").strip()[:3000]
        if not title or not description:
            return _deterministic_listing_copy(product, cfg)
        tags = [str(t).strip().lstrip("#")[:40] for t in (parsed.get("tags") or []) if str(t).strip()][:20]
        return {
            "title": title,
            "description": description,
            "tags": tags,
            "strategy": {
                "provider": f"openai:{model}",
                "copy_language": lang,
                "rationale_en": str(parsed.get("rationale_en") or "Generated with OpenAI from verified Shopify catalog data.")[:400],
            },
        }
    except Exception as exc:
        log.warning("Marketplace Agent OpenAI copy generation failed (%s); falling back to deterministic copy", exc)
        return _deterministic_listing_copy(product, cfg)


def ranked_catalog(store: str) -> list[dict[str, Any]]:
    canon = repo.canonical_store(store)
    cfg = repo.get_config(canon)
    products = social_shopify.list_active_products(canon)
    recent = repo.recent_product_ids(canon, days=int(cfg.get("rotation_days") or 14))
    return social_shopify.rank_products(
        products,
        season=social_shopify.current_season(),
        minimum_inventory=int(cfg.get("minimum_inventory") or 1),
        recent_ids=recent,
    )


def draft_listing(
    store: str,
    *,
    product_id: str | None = None,
    target_profile_id: str = "",
    city: str = "",
    publish_mode: str | None = None,
) -> dict[str, Any]:
    canon = repo.canonical_store(store)
    cfg = repo.get_config(canon)
    ranked = ranked_catalog(canon)
    if not ranked:
        raise RuntimeError("No eligible active in-stock Shopify products found for this store.")

    chosen = None
    if product_id:
        pid = str(product_id).strip()
        chosen = next(
            (p for p in ranked if str(p.get("id")) == pid or str(p.get("id") or "").endswith("/" + pid.split("/")[-1])),
            None,
        )
        if not chosen:
            raise RuntimeError("Selected product is not active or does not meet minimum inventory.")
    else:
        recent = repo.recent_product_ids(canon, days=int(cfg.get("rotation_days") or 14))
        chosen = next((p for p in ranked if str(p.get("id")) not in recent), ranked[0])

    copy = _generate_listing_copy(chosen, cfg)
    image_urls = [
        str(img.get("url")).strip()
        for img in (chosen.get("images") or [])
        if isinstance(img, dict) and str(img.get("url") or "").startswith("https://")
    ][:10]

    return repo.create_listing(
        canon,
        {
            "status": "draft",
            "shopify_product_id": chosen.get("id") or "",
            "shopify_handle": chosen.get("handle") or "",
            "product": {
                "id": chosen.get("id"),
                "title": chosen.get("title"),
                "handle": chosen.get("handle"),
                "price": chosen.get("price"),
                "compare_at_price": chosen.get("compare_at_price"),
                "inventory": chosen.get("inventory"),
                "url": chosen.get("url"),
                "images": (chosen.get("images") or [])[:4],
                "available_sizes": _available_sizes(chosen),
            },
            "title": copy["title"],
            "price_mad": float(chosen.get("price") or 0),
            "category": cfg.get("default_category") or "Baby & children",
            "condition": cfg.get("default_condition") or "New",
            "location": city.strip() or cfg.get("default_city") or "Casablanca",
            "description": copy["description"],
            "images": image_urls,
            "tags": copy["tags"],
            "strategy": copy["strategy"],
            "target_profile_id": target_profile_id.strip() or cfg.get("default_profile_id") or "",
            "publish_mode": publish_mode or cfg.get("publish_mode") or "assisted",
        },
    )


def draft_batch(store: str, *, count: int = 3, target_profile_id: str = "") -> list[dict[str, Any]]:
    canon = repo.canonical_store(store)
    cfg = repo.get_config(canon)
    cap = max(1, min(int(cfg.get("daily_listing_cap") or 5), int(count or 3)))
    ranked = ranked_catalog(canon)
    recent = repo.recent_product_ids(canon, days=int(cfg.get("rotation_days") or 14))
    fresh = [p for p in ranked if str(p.get("id")) not in recent]
    pool = social_shopify.diversify(fresh or ranked, cap)
    created: list[dict[str, Any]] = []
    for product in pool[:cap]:
        created.append(
            draft_listing(
                canon,
                product_id=str(product.get("id") or ""),
                target_profile_id=target_profile_id,
            )
        )
    return created


def approve_and_queue_listing(
    store: str,
    listing_id: str,
    *,
    target_profile_id: str | None = None,
    publish_mode: str | None = None,
) -> dict[str, Any]:
    canon = repo.canonical_store(store)
    cfg = repo.get_config(canon, include_secrets=True)
    listing = repo.get_listing(canon, listing_id)
    if not listing:
        raise RuntimeError("Listing draft not found for this store.")
    if listing["status"] == "published":
        return listing
    patch: dict[str, Any] = {}
    if target_profile_id is not None:
        patch["target_profile_id"] = target_profile_id
    if publish_mode in ("assisted", "auto"):
        patch["publish_mode"] = publish_mode
    if patch:
        listing = repo.update_listing(canon, listing_id, patch) or listing

    remote = chattbase_client.push_listing(cfg, listing)
    updated = repo.update_listing(
        canon,
        listing_id,
        {
            "status": remote.get("status") or "queued",
            "chattbase_listing_id": remote.get("id") or "",
            "error": None,
        },
    )
    return updated or listing


def sync_from_chattbase(store: str) -> dict[str, Any]:
    canon = repo.canonical_store(store)
    cfg = repo.get_config(canon, include_secrets=True)
    if not cfg.get("chattbase_base_url") or not cfg.get("chattbase_agent_key"):
        return {"connected": False, "synced_listings": 0, "profiles": [], "conversations": []}

    status_data = chattbase_client.check_connection(cfg)
    remote_listings = chattbase_client.list_remote_listings(cfg)
    synced = 0
    for item in remote_listings:
        res = repo.update_listing_by_external_or_chattbase(
            canon,
            external_ref=str(item.get("external_ref") or ""),
            chattbase_listing_id=str(item.get("id") or ""),
            patch={
                "status": item.get("status") or "queued",
                "chattbase_listing_id": item.get("id") or "",
                "fb_listing_id": item.get("fb_listing_id") or "",
                "fb_listing_url": item.get("fb_listing_url") or "",
                "error": {"message": item["error"]} if item.get("error") else None,
            },
        )
        if res:
            synced += 1
    conversations = chattbase_client.list_conversations(cfg, limit=50)
    return {
        "connected": True,
        "workspace": status_data.get("workspace"),
        "profiles": status_data.get("profiles") or [],
        "counts": status_data.get("counts") or {},
        "ai_mode": (status_data.get("settings") or {}).get("ai_mode", "copilot"),
        "synced_listings": synced,
        "conversations": conversations,
    }


def handle_chattbase_webhook(store: str, event_type: str, data: dict[str, Any]) -> dict[str, Any]:
    canon = repo.canonical_store(store)
    recorded = repo.record_event(canon, event_type, data)
    if event_type.startswith("marketplace.listing.") and isinstance(data, dict):
        repo.update_listing_by_external_or_chattbase(
            canon,
            external_ref=str(data.get("external_ref") or ""),
            chattbase_listing_id=str(data.get("id") or ""),
            patch={
                "status": data.get("status") or event_type.split(".")[-1],
                "fb_listing_id": data.get("fb_listing_id") or "",
                "fb_listing_url": data.get("fb_listing_url") or "",
                "error": {"message": data["error"]} if data.get("error") else None,
            },
        )
    return recorded


def dashboard(store: str) -> dict[str, Any]:
    canon = repo.canonical_store(store)
    cfg = repo.get_config(canon, include_secrets=False)
    listings = repo.list_listings(canon, limit=80)
    events = repo.list_events(canon, limit=25)

    bridge: dict[str, Any] = {"connected": False, "profiles": [], "counts": {}, "error": ""}
    cfg_secret = repo.get_config(canon, include_secrets=True)
    if cfg_secret.get("chattbase_base_url") and cfg_secret.get("chattbase_agent_key"):
        try:
            st = chattbase_client.check_connection(cfg_secret)
            bridge = {
                "connected": True,
                "workspace": st.get("workspace"),
                "profiles": st.get("profiles") or [],
                "counts": st.get("counts") or {},
                "ai_mode": (st.get("settings") or {}).get("ai_mode", "copilot"),
                "error": "",
            }
        except Exception as exc:
            bridge["error"] = str(exc)

    summary = {
        "drafts": sum(1 for x in listings if x["status"] == "draft"),
        "queued": sum(1 for x in listings if x["status"] in ("queued", "prefilling", "awaiting_review")),
        "published": sum(1 for x in listings if x["status"] == "published"),
        "failed": sum(1 for x in listings if x["status"] == "failed"),
        "active_profiles": len([p for p in bridge.get("profiles") or [] if p.get("active")]),
        "open_chats": int((bridge.get("counts") or {}).get("threads_total") or 0),
    }
    return {
        "store": canon,
        "config": cfg,
        "bridge": bridge,
        "summary": summary,
        "listings": listings,
        "events": events,
    }
