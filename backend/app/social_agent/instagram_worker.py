"""Advance one due Instagram delivery. The dedicated cron runs this under flock."""

import argparse
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from app.social_agent import delivery, meta, repository as repo, service, shopify


OWNER = "instagram_worker"
MARKER = repo.INSTAGRAM_RECOVERY_KEY
LEASE = timedelta(minutes=20)
PRODUCT_QUERY = """
query RecoveryProduct($id: ID!) {
  shop { currencyCode }
  product(id: $id) {
    id status title totalInventory onlineStoreUrl
    variants(first: 50) { nodes { id price compareAtPrice availableForSale inventoryQuantity } }
  }
}
"""


class ProductHold(RuntimeError):
    pass


def stamp(value: datetime) -> str:
    return value.isoformat() + "Z"


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)


def check_product(post: dict, config: dict) -> None:
    saved = post["product"]
    result = shopify._gql_store(post["store"], PRODUCT_QUERY, {"id": post["product_id"]})
    node = result.get("product")
    if not node or node["id"] != saved.get("id") or node["status"] != "ACTIVE":
        raise ProductHold("Product is no longer active in this store.")
    current = shopify._normalize_product(node)
    variants = node["variants"]["nodes"]
    available = [v for v in variants if v.get("availableForSale") and int(v.get("inventoryQuantity") or 0) > 0]
    if current["inventory"] < max(1, int(config["minimum_inventory"])) or not available:
        raise ProductHold("Current Shopify stock is insufficient.")
    if not current["url"] or current["url"].rstrip("/") != str(saved.get("url") or "").rstrip("/"):
        raise ProductHold("The storefront link changed.")
    if (not saved.get("price") or current["price"] != saved["price"]
            or current["compare_at_price"] != saved.get("compare_at_price")
            or result["shop"]["currencyCode"] != saved.get("currency", "MAD")
            or not any(shopify._number(v["price"]) == current["price"] for v in available)):
        raise ProductHold("The approved pricing or availability at that price changed.")
    strategy = post.get("strategy") or {}
    if strategy.get("offer_type") == "quantity" and (
        not config.get("quantity_offer_enabled") or not config.get("approved_quantity_offer_ar")
        or config["approved_quantity_offer_ar"].strip() != str(strategy.get("offer_text_ar") or "").strip()
    ):
        raise ProductHold("The approved quantity offer changed.")


def candidate(store: str, now: datetime, *, can_send: bool) -> dict | None:
    model = repo.SocialAgentPost
    with repo.db.SessionLocal() as session:
        rows = session.query(model.id, model.updated_at, model.status, model.platforms_json, model.scheduled_for).filter(
            model.store == store, model.status.in_(["approved", "partial", "publish_failed", "publishing"]),
            model.scheduled_for <= now,
        ).order_by(model.scheduled_for, model.id)
        options = []
        for row in rows:
            ig = (repo.loads(row.platforms_json, {}) or {}).get("instagram") or {}
            if ig.get("id") or (row.status == "publishing" and
                (ig.get("managed_by") != OWNER or not ig.get("lease") or row.updated_at > now - LEASE)):
                continue
            if ig.get("next_retry_at") and parse(ig["next_retry_at"]) > now:
                continue
            verifying = ig.get("verification_required") or ig.get("phase") in {"submitting", "verifying"}
            if can_send or verifying:
                # Finish active transactions before starting another one.
                rank = 0 if verifying else 1 if ig.get("container_id") else 2
                options.append((rank, row.scheduled_for, row.id, row.updated_at))
    if not options:
        return None
    _, _, post_id, revision = min(options)
    selected = repo.get_post(post_id)
    return selected if selected and selected["updated_at"] == stamp(revision) else None


def in_window(config: dict, now: datetime) -> bool:
    local = now.replace(tzinfo=timezone.utc).astimezone(service._tz(config)).time().replace(second=0, microsecond=0)
    start = service._parse_hhmm(config.get("posting_window_start") or "12:00", "12:00")
    end = service._parse_hhmm(config.get("posting_window_end") or "00:00", "00:00")
    return start <= local <= end if start < end else local >= start or local <= end


def tick(store: str, *, dry_run: bool = False) -> dict[str, Any]:
    store = repo.canonical_store(store)
    config = repo.get_config(store)
    now = repo.utcnow()
    marker = repo.db.get_app_setting(store, MARKER) or {}

    def report(phase, text, **fields):
        marker.update(last_tick_at=stamp(repo.utcnow()), phase=phase, last_outcome=text, **fields)
        if not dry_run:
            repo.db.set_app_setting(store, MARKER, marker)
        return dict(marker)

    if not config["enabled"] or not config["live_publish"]:
        return report("paused", "Agency or live publishing is off.")
    ready_at = marker.get("next_publish_at")
    can_send = in_window(config, now) and (not ready_at or parse(ready_at) <= now)
    post = candidate(store, now, can_send=can_send or dry_run)
    if not post:
        return report("idle" if can_send else "retry_wait", "No eligible action due in this interval.")
    platforms = dict(post["platforms"] or {})
    ig = dict(platforms.get("instagram") or {})
    marker["last_post_id"] = post["id"]
    if dry_run:
        try:
            delivery.approved_image(post)
            check_product(post, config)
            meta.require_publishing_available(store, "instagram")
        except Exception as error:
            return report("held", str(error)[:400])
        return report("idle", "Reviewed post passes current product and access checks.", within_posting_interval=can_send)

    original = ig.get("origin_status") if ig.get("managed_by") == OWNER else post["status"]
    ig.update(managed_by=OWNER, lease=True, origin_status=original, phase=ig.get("phase") or "preparing")
    original_error = dict(post.get("error") or {})

    def save(status: str, error: dict | None = None):
        nonlocal post
        platforms["instagram"] = dict(ig)
        post = repo.save_delivery_state(post, status=status, platforms=platforms, error=error)

    # CAS ownership before any call that can affect publication. A stale caller
    # cannot overwrite a receipt or take an operator's reserved handoff.
    save("publishing", original_error)
    report("processing", "Checking Instagram delivery.")
    attempts = int(ig.get("attempts") or 0)

    def defer(phase: str, reason: str, minutes: int):
        ig.update(phase=phase, reason=reason[:450], next_retry_at=stamp(repo.utcnow() + timedelta(minutes=minutes)))
        ig.pop("lease", None)
        state = "partial" if (platforms.get("facebook") or {}).get("id") else (
            "approved" if original == "approved" else "publish_failed")
        save(state, original_error)
        return report(phase, reason[:450])

    def complete(receipt: dict, phase: str):
        nonlocal ig
        if not receipt.get("id"):
            raise meta.PublicationUncertain("Instagram returned no receipt for this submission.")
        ig = {**receipt, "source": OWNER, "confirmed_at": stamp(repo.utcnow())}
        fb_done = bool((platforms.get("facebook") or {}).get("id"))
        remaining = {k: v for k, v in (original_error.get("platform_errors") or {}).items() if k != "instagram"}
        error = {**original_error, "platform_errors": remaining,
                 "auto_retry_paused": bool(remaining and all(meta.is_permission_error(v) for v in remaining.values()))}
        save("published" if fb_done else "partial", error if remaining and not fb_done else None)
        return report(phase, "Instagram publication receipt saved.")

    # All network failures are handled relative to the durable send checkpoint.
    # A sent final request is never replayed based solely on an empty media list.
    try:
        image = delivery.approved_image(post)
        # A reviewed animation goes out as a Reel (media_type VIDEO) with the still as its cover.
        video = delivery.approved_animation(post)
        as_reel = {"media_types": ("IMAGE", "VIDEO")} if video else {}
        caption = service._caption(post)
        if not (post.get("strategy") or {}).get("caption_ar") or not caption.strip():
            raise ProductHold("The approved caption is missing.")
        container = ig.get("container_id")
        if ig.get("verification_required"):
            since = parse(ig.get("submitted_at") or post["created_at"]) - timedelta(minutes=5)
            receipt = meta.find_instagram_receipt(store, caption, since, **as_reel)
            if receipt:
                return complete(receipt, "reconciled")
            if not container:
                return defer("verifying", "Awaiting confirmation of an earlier Instagram submission.", 60)
            status = meta.get_instagram_container_status(store, container)
            if status != "EXPIRED":
                return defer("verifying", "Checking the submitted container and live feed for its receipt.", 15)
            # EXPIRED denotes an unpublished container. The full media scan
            # above found no matching post. A fresh container is now safe.
            ig.pop("verification_required", None)
            ig.pop("container_id", None)
            return defer("retry_wait", "Unpublished container expired. Preparing another attempt.", 5)

        if not can_send:
            return defer("retry_wait", "Waiting for the store's publishing interval.", 5)
        check_product(post, config)
        meta.require_publishing_available(store, "instagram")
        if not container:
            since = parse(post["created_at"]) - timedelta(minutes=5)
            receipt = meta.find_instagram_receipt(store, caption, since, **as_reel)
            if receipt:
                return complete(receipt, "reconciled")
            ig["attempts"] = attempts + 1
            container = meta.create_instagram_container(store, image, caption, post["strategy"].get("alt_text_ar") or "",
                                                       **({"video_url": video} if video else {}))
            ig.update(container_id=container, phase="waiting_media")
            save("publishing", original_error)
        status = meta.get_instagram_container_status(store, container)
        if status == "IN_PROGRESS":
            return defer("waiting_media", "Instagram is processing the approved image.", 5)
        if status == "PUBLISHED":
            ig["verification_required"] = True
            return defer("verifying", "Instagram reports the container published. Looking up its receipt.", 5)
        if status in {"EXPIRED", "ERROR"}:
            ig.pop("container_id", None)
            return defer("retry_wait", "Instagram could not process the image. Retrying with a fresh container.", 30)
        if status != "FINISHED":
            return defer("waiting_media", "Waiting for a recognized Instagram media status.", 15)
        live = repo.get_config(store)
        if not live["enabled"] or not live["live_publish"] or not in_window(live, repo.utcnow()):
            return defer("retry_wait", "Store publishing is paused or outside the posting window.", 5)
        ig.update(phase="submitting", verification_required=True, submitted_at=stamp(repo.utcnow()))
        save("publishing", original_error)
        interval = max(2, int(live["post_interval_minutes"]))
        report("processing", "Submitting the prepared Instagram image.",
               next_publish_at=stamp(repo.utcnow() + timedelta(minutes=interval)))
        try:
            receipt = meta.publish_ready_instagram_container(store, container)
        except meta._MetaAPIError as error:
            # An explicit rejection is distinct from a lost publish response.
            ig.pop("verification_required", None)
            if error.code != "9007":
                ig.pop("container_id", None)
            return defer("retry_wait", str(error), max(15, interval))
        return complete(receipt, "published")
    except ProductHold as error:
        return defer("held", str(error), 24 * 60)
    except Exception as error:
        if ig.get("id"):
            # The send succeeded. A database/heartbeat error must never turn a
            # confirmed receipt into another attempt. The checkpoint survives.
            raise
        if ig.get("verification_required"):
            return defer("verifying", str(error), 15)
        ig["attempts"] = attempts + 1
        return defer("retry_wait", str(error), min(360, 5 * 2 ** min(7, attempts)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Recover due posts for one store on Instagram.")
    parser.add_argument("--store", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(json.dumps(tick(args.store, dry_run=args.dry_run), ensure_ascii=True))
