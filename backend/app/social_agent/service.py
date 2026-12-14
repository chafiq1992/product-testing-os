from __future__ import annotations

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time as dt_time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.shopify_store_registry import configured_store_labels
from app.social_agent import content_themes
from app.social_agent import delivery, meta, repository as repo, shopify
from app.social_agent.openai_agents import (
    analyze_learning,
    animation_to_mp4,
    create_strategy,
    data_url_bytes,
    generate_animation,
    generate_candidate,
    image_generator_status,
    openai_connection_status,
    repair_strategy,
    repair_candidate,
    review_animation,
    review_candidate,
)


def _safe_error(error: BaseException) -> dict[str, str]:
    return {"type": type(error).__name__, "message": str(error)[:1500]}


def _require_agency_enabled(config: dict[str, Any]) -> None:
    if not config.get("enabled"):
        raise RuntimeError("The social agency is OFF. Turn it on before generating, queueing, or automatically publishing posts")


def _tz(config: dict[str, Any]) -> ZoneInfo:
    try:
        return ZoneInfo(str(config.get("timezone") or "Africa/Casablanca"))
    except Exception:
        return ZoneInfo("Africa/Casablanca")


def _parse_hhmm(value: str, fallback: str) -> dt_time:
    try:
        hour, minute = [int(x) for x in str(value).split(":", 1)]
        return dt_time(max(0, min(hour, 23)), max(0, min(minute, 59)))
    except Exception:
        hour, minute = [int(x) for x in fallback.split(":", 1)]
        return dt_time(hour, minute)


def _scheduled_utc(config: dict[str, Any], local_day: date, slot: str, position: int) -> datetime:
    if slot == "rolling":
        base_value = config.get("posting_window_start")
        fallback = "12:00"
    else:
        base_value = config.get("midday_time") if slot == "midday" else config.get("evening_time")
        fallback = "14:00" if slot == "midday" else "17:00"
    base_time = _parse_hhmm(str(base_value or ""), fallback)
    interval = (
        int(config.get("midday_post_interval_minutes") or 8)
        if slot == "midday" else int(config.get("post_interval_minutes") or 30)
    )
    local_dt = datetime.combine(local_day, base_time, tzinfo=_tz(config)) + timedelta(minutes=interval * position)
    if slot == "evening":
        end_time = _parse_hhmm(str(config.get("evening_end_time") or ""), "23:59")
        end_local = datetime.combine(local_day, end_time, tzinfo=_tz(config))
        if local_dt > end_local:
            raise ValueError(
                "The evening batch does not fit inside the configured posting window; "
                "reduce posts or interval, or move the evening end later"
            )
    return local_dt.astimezone(timezone.utc).replace(tzinfo=None)


def _rolling_schedule_local(config: dict[str, Any], local_day: date) -> list[datetime]:
    """Return every publish slot in the configured local rolling window.

    An end time at or before the start is interpreted as the following day, so
    12:00 -> 00:00 includes the midnight post and yields 25 half-hour slots.
    """
    zone = _tz(config)
    start = datetime.combine(
        local_day, _parse_hhmm(str(config.get("posting_window_start") or ""), "12:00"), tzinfo=zone,
    )
    end = datetime.combine(
        local_day, _parse_hhmm(str(config.get("posting_window_end") or ""), "00:00"), tzinfo=zone,
    )
    if end <= start:
        end += timedelta(days=1)
    interval = max(2, min(60, int(config.get("post_interval_minutes") or 30)))
    slots: list[datetime] = []
    current = start
    while current <= end and len(slots) < 100:
        slots.append(current)
        current += timedelta(minutes=interval)
    return slots


def _rolling_groups(config: dict[str, Any], local_day: date) -> list[list[datetime]]:
    size = max(1, min(5, int(config.get("batch_size") or 5)))
    slots = _rolling_schedule_local(config, local_day)
    return [slots[index:index + size] for index in range(0, len(slots), size)]


def _effective_rolling_groups(store: str, config: dict[str, Any], local_day: date) -> list[list[datetime]]:
    groups = _rolling_groups(config, local_day)
    started = next((run for run in repo.list_runs(store, limit=100)
                    if run.get("slot") == "rolling" and (run.get("context") or {}).get("start_now_date") == local_day.isoformat()), None)
    if not started:
        return groups
    try:
        index = int(started["batch_key"].rsplit(":", 1)[1])
        context = started["context"]
        actual = [datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(_tz(config)) for value in context["scheduled_for"]]
        original = [datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(_tz(config)) for value in context["original_scheduled_for"]]
        shift = max(timedelta(0), max(actual) - max(original))
        groups[index] = actual
        for following in range(index + 1, len(groups)):
            groups[following] = [value + shift for value in groups[following]]
    except (KeyError, ValueError, IndexError, TypeError):
        pass
    return groups


def _utc_naive(local_value: datetime) -> datetime:
    return local_value.astimezone(timezone.utc).replace(tzinfo=None)


def _planned_utc(context: dict[str, Any], position: int) -> datetime | None:
    values = context.get("scheduled_for") or []
    if position >= len(values):
        return None
    try:
        return datetime.fromisoformat(str(values[position]).replace("Z", "+00:00")).astimezone(timezone.utc).replace(tzinfo=None)
    except Exception:
        return None


def _batch_key(store: str, local_day: date, slot: str) -> str:
    return f"{repo.canonical_store(store)}:{local_day.isoformat()}:{slot}"


def _rolling_batch_key(store: str, local_day: date, batch_index: int) -> str:
    return f"{repo.canonical_store(store)}:{local_day.isoformat()}:rolling:{batch_index:02d}"


def catalog_preview(store: str | None, limit: int = 20) -> dict[str, Any]:
    config = repo.get_config(store)
    season = shopify.current_season(datetime.now(_tz(config)))
    products = shopify.list_active_products(store, first=max(50, limit * 3))
    ranked = shopify.rank_products(
        products, season=season, minimum_inventory=int(config.get("minimum_inventory") or 1),
        recent_ids=repo.recent_product_ids(store),
    )
    return {
        "season": season, "products": ranked[:max(1, min(limit, 50))],
        "active_count": len(products), "eligible_count": len(ranked),
    }


def _create_scheduled_run(
    store_name: str, *, key: str, slot: str, local_day: date, scheduled: list[datetime],
) -> dict[str, Any]:
    existing = repo.get_run_by_key(key)
    if existing:
        return existing
    config = repo.get_config(store_name)
    target = len(scheduled)
    # Rank a wide slice of the catalog so the batch can mix product families.
    preview = catalog_preview(store_name, limit=50)
    products = shopify.diversify(preview.get("products") or [], target)
    if len(products) < target:
        raise RuntimeError(f"Only {len(products)} eligible active product(s) meet the inventory and media rules")
    selected = products[:target]
    backups = products[target:target * int(config.get("max_review_attempts") or 3)]
    context = {
        "local_date": local_day.isoformat(), "season": preview.get("season"),
        "products": selected, "backup_products": backups,
        "catalog_active_count": int(preview.get("active_count") or 0),
        "catalog_eligible_count": int(preview.get("eligible_count") or 0),
        "scheduled_for": [_utc_naive(value).isoformat() + "Z" for value in scheduled],
        "config_snapshot": {
            config_key: config.get(config_key) for config_key in (
                "timezone", "schedule_mode", "posting_window_start", "posting_window_end",
                "midday_time", "evening_time", "evening_end_time", "batch_size",
                "midday_post_interval_minutes", "post_interval_minutes",
                "image_provider", "gemini_image_model",
                "creative_variants", "minimum_review_score", "quantity_offer_enabled",
                "max_review_attempts", "approved_quantity_offer_ar", "brand_notes", "hashtags", "live_publish",
            )
        },
    }
    return repo.create_run(store_name, key, slot, target, context)


def queue_rolling_batch(store: str | None, local_day: date, batch_index: int) -> dict[str, Any]:
    store_name = repo.canonical_store(store)
    config = repo.get_config(store_name)
    _require_agency_enabled(config)
    groups = _effective_rolling_groups(store_name, config, local_day)
    if batch_index < 0 or batch_index >= len(groups):
        raise ValueError("rolling batch index is outside the daily posting window")
    return _create_scheduled_run(
        store_name,
        key=_rolling_batch_key(store_name, local_day, batch_index),
        slot="rolling",
        local_day=local_day,
        scheduled=groups[batch_index],
    )


def _queue_current_rolling_batch(store: str | None, local_day: date | None = None) -> dict[str, Any]:
    store_name = repo.canonical_store(store)
    config = repo.get_config(store_name)
    local_now = datetime.now(_tz(config))
    local_day = local_day or local_now.date()
    groups = _effective_rolling_groups(store_name, config, local_day)
    prepare_before = timedelta(minutes=int(config.get("prepare_minutes_before") or 60))
    interval = timedelta(minutes=int(config.get("post_interval_minutes") or 30))
    active = [
        index for index, group in enumerate(groups)
        if group[0] - prepare_before <= local_now <= group[-1] + interval
    ]
    for index in reversed(active):
        if not repo.get_run_by_key(_rolling_batch_key(store_name, local_day, index)):
            return queue_rolling_batch(store_name, local_day, index)
    if active:
        return queue_rolling_batch(store_name, local_day, active[-1])
    upcoming = next((index for index, group in enumerate(groups) if group[0] > local_now), len(groups) - 1)
    return queue_rolling_batch(store_name, local_day, upcoming)


def queue_batch(store: str | None, slot: str, local_day: date | None = None) -> dict[str, Any]:
    store_name = repo.canonical_store(store)
    if slot not in {"midday", "evening", "rolling"}:
        raise ValueError("slot must be midday, evening, or rolling")
    config = repo.get_config(store_name)
    _require_agency_enabled(config)
    local_day = local_day or datetime.now(_tz(config)).date()
    if slot == "rolling":
        return _queue_current_rolling_batch(store_name, local_day)
    key = _batch_key(store_name, local_day, slot)
    target = int(config.get("batch_size") or 5)
    scheduled = [
        _scheduled_utc(config, local_day, slot, position).replace(tzinfo=timezone.utc).astimezone(_tz(config))
        for position in range(target)
    ]
    return _create_scheduled_run(store_name, key=key, slot=slot, local_day=local_day, scheduled=scheduled)


def start_now(store: str | None) -> dict[str, Any]:
    """Start today's batch without changing the recurring schedule or master switch."""
    store_name = repo.canonical_store(store)
    config = repo.get_config(store_name)
    _require_agency_enabled(config)
    local_now = datetime.now(_tz(config))
    local_day = local_now.date()
    runs = repo.list_runs(store_name, limit=100)
    already = next((run for run in runs if (run.get("context") or {}).get("start_now_date") == local_day.isoformat()), None)
    if already:
        return {"run": already, "already_started": True, "prepared": None}
    # Reuse today's unfinished plan, including approved posts awaiting their clock time.
    pending = []
    for run in runs:
        if (run.get("context") or {}).get("local_date") != local_day.isoformat():
            continue
        posts = repo.list_run_posts(run["id"])
        if len(posts) < int(run["target_count"]) or any(
            post.get("status") not in {"published", "partial"} for post in posts
        ):
            pending.append(run)
    if pending:
        run = min(pending, key=lambda item: str(((item.get("context") or {}).get("scheduled_for") or [""])[0]))
    elif config.get("schedule_mode") == "rolling":
        groups = _rolling_groups(config, local_day)
        index = max((i for i, group in enumerate(groups) if group[0] <= local_now), default=0)
        run = queue_rolling_batch(store_name, local_day, index)
    else:
        evening = datetime.combine(local_day, _parse_hhmm(str(config.get("evening_time")), "17:00"), tzinfo=_tz(config))
        run = queue_batch(store_name, "evening" if local_now >= evening else "midday", local_day)
    interval = int(config.get("midday_post_interval_minutes") or 8) if run["slot"] == "midday" else int(config.get("post_interval_minutes") or 30)
    run = repo.start_run_now(run["id"], local_day.isoformat(), _utc_naive(local_now), interval)
    claimed = repo.claim_run(run["id"])
    prepared = prepare_one(run["id"]) if claimed else None
    return {"run": repo.get_run(run["id"]), "already_started": False, "prepared": prepared}


def _candidate_file_name(post_id: str, candidate: int, mime_type: str) -> str:
    ext = ".png" if "png" in mime_type else ".jpg"
    digest = hashlib.sha1(f"{post_id}:{candidate}".encode("utf-8")).hexdigest()[:10]
    return f"social-{post_id[:8]}-{digest}-v{candidate}{ext}"


def _animation_due(store: str | None, config: dict[str, Any], post_id: str) -> bool:
    """One in every animated_every approved posts gets an animated version (0 keeps it off)."""
    every = int(config.get("animated_every") or 0)
    if every < 2:
        return False
    selected = [
        next((asset for asset in item.get("assets") or [] if asset.get("selected")), None)
        for item in repo.list_posts(store, limit=40) if item.get("id") != post_id
    ]
    approved = [asset for asset in selected if asset]
    since = next((index for index, asset in enumerate(approved) if asset.get("animation")), len(approved))
    return since >= every - 1


def _animate(store: str | None, product: dict[str, Any], strategy: dict[str, Any], winner: dict[str, Any],
             config: dict[str, Any], post_id: str) -> dict[str, Any]:
    """Animate the approved poster, review its frames and host it as an MP4. A failure keeps the still post."""
    record: dict[str, Any] = {"model": config.get("animated_image_model"),
                              "frame_count": config.get("animated_frame_count"),
                              "created_at": repo.utcnow().isoformat() + "Z"}
    try:
        gif = generate_animation(product, strategy, winner["data_url"], config)
        review = review_animation(product, strategy, gif, config, int(winner["candidate"]))
        record["review"] = review
        if review.get("decision") != "approve":
            return {**record, "status": "rejected"}
        video = animation_to_mp4(gif, int(config.get("animated_video_seconds") or 6))
        digest = hashlib.sha1(f"{post_id}:{winner['candidate']}:animated".encode("utf-8")).hexdigest()[:10]
        uploaded = shopify.upload_file_bytes(
            store, filename=f"social-{post_id[:8]}-{digest}-animated.mp4", content=video, mime_type="video/mp4",
            alt_text=strategy.get("alt_text_ar") or product.get("title") or "Product", content_type="VIDEO",
            timeout_seconds=300,
        )
        if not uploaded or not uploaded.get("url"):
            raise RuntimeError("Shopify did not return a hosted video URL.")
        return {**record, "status": "approved", "video": uploaded, "seconds": int(config.get("animated_video_seconds") or 6)}
    except Exception as error:
        return {**record, "status": "failed", "error": _safe_error(error)}


def prepare_one(run_id: str, *, manual_post_id: str | None = None) -> dict[str, Any]:
    run = repo.get_run(run_id)
    if not run:
        raise RuntimeError("Social batch not found")
    config = repo.get_config(run.get("store"))
    if not manual_post_id:
        _require_agency_enabled(config)
    max_attempts = int(config.get("max_review_attempts") or 3)
    existing = repo.list_run_posts(run_id)
    retry_post = next(
        (
            item for item in existing
            if item.get("status") in {"generating", "failed", "rejected"}
            and int(item.get("attempts") or 0) < max_attempts
        ),
        None,
    )
    if manual_post_id:
        retry_post = next((item for item in existing if item["id"] == manual_post_id), None)
        if not retry_post:
            raise RuntimeError("Manual review post not found in this batch")
        # One explicitly requested replacement, held for human review even if AI approves.
        max_attempts = int(retry_post.get("attempts") or 0) + 1
        config = {**config, "creative_variants": 1}
    position = int(retry_post.get("position")) if retry_post else len(existing)
    if position >= int(run.get("target_count") or 0):
        return {"run": repo.refresh_run_progress(run_id), "post": None}
    context = run.get("context") or {}
    products = context.get("products") or []
    if position >= len(products):
        repo.update_run(run_id, status="failed", error={"message": "Batch product plan is incomplete"})
        raise RuntimeError("Batch product plan is incomplete")
    product = products[position]
    if retry_post:
        # A reviewer retry fixes the same merchandise; never attach an old review
        # or successful concept to a silently substituted backup product.
        product = retry_post.get("product") or product
    scheduled = _planned_utc(context, position) or _scheduled_utc(
        config, date.fromisoformat(str(context.get("local_date"))), str(run.get("slot")), position,
    )
    post = (
        repo.update_post(str(retry_post["id"]), status="generating", error=None, product=product)
        if retry_post else
        repo.create_post(
            run_id=run_id, store=str(run.get("store")), slot=str(run.get("slot")),
            position=position, scheduled_for=scheduled, product=product,
        )
    )
    if not post:
        raise RuntimeError("Could not create or recover the social post job")
    attempt_number = int(post.get("attempts") or 0) + 1
    generated: dict[int, str] = {}
    reviewed: list[dict[str, Any]] = []
    try:
        previous_strategy = (retry_post or {}).get("strategy") or {}
        previous_review = (retry_post or {}).get("review") or {}
        history = list(previous_review.get("attempt_history") or [])
        # A printed headline the reviewer found illogical cannot be fixed by repairing
        # the image or the caption, so that retry starts from a new strategy.
        headline_rejected = bool(previous_review.get("headline_logic_errors"))
        if (previous_strategy.get("source_product_id") == product.get("id") and previous_strategy.get("image_copy")
                and not headline_rejected):
            strategy = dict(previous_strategy)
            if previous_review.get("decision") == "reject":
                correction = json.dumps({key: previous_review.get(key) for key in (
                    "source_product_differences", "visual_errors", "image_text_errors", "repair_instruction",
                )}, ensure_ascii=False)
                strategy["visual_directions"] = [
                    str(direction).split("\nPrevious rejection to correct:")[0]
                    + "\nPrevious rejection to correct: " + correction
                    for direction in strategy.get("visual_directions") or []
                ]
        else:
            learning = repo.get_learning(run.get("store"))
            # Rotate post subjects (and the Instagram offer) across this store's recent posts.
            recent = [item for item in repo.list_posts(run.get("store"), limit=40) if item.get("id") != post["id"]]
            recent_themes = [(item.get("strategy") or {}).get("theme") for item in recent]
            subject = content_themes.choose(recent_themes, product, config, scheduled)
            # Recent headlines and hooks, so new copy does not repeat their wording.
            recent_copy = [
                {"theme": s.get("theme"), "headline": s.get("image_headline_ar"), "hook": str(s.get("hook_ar") or "")[:140]}
                for s in ((item.get("strategy") or {}) for item in recent[:8])
                if s.get("image_headline_ar") or s.get("hook_ar")
            ]
            if headline_rejected:
                recent_copy.insert(0, {
                    "headline": previous_strategy.get("image_headline_ar"),
                    "rejected_because": list(previous_review.get("headline_logic_errors") or [])[:3],
                })
            strategy = create_strategy(product, config, learning, slot=str(run.get("slot")), position=position,
                                       subject=subject, recent_copy=recent_copy)
        strategy["source_product_id"] = product.get("id")
        repo.update_post(post["id"], strategy=strategy, attempts=attempt_number, review=None, assets=[])
        directions = list(strategy.get("visual_directions") or [])
        wanted = int(config.get("creative_variants") or 1)
        while len(directions) < wanted:
            directions.append(f"Alternative premium product-first composition {len(directions) + 1}")
        generation_errors = []
        with ThreadPoolExecutor(max_workers=min(3, wanted)) as pool:
            futures = {
                pool.submit(generate_candidate, product, strategy, directions[index], index + 1, config): index + 1
                for index in range(wanted)
            }
            for future in as_completed(futures):
                try:
                    generated[futures[future]] = future.result()
                except Exception as error:
                    generation_errors.append(error)
        if not generated:
            raise generation_errors[0]
        with ThreadPoolExecutor(max_workers=min(3, len(generated))) as pool:
            futures = {
                pool.submit(review_candidate, product, strategy, data_url, config, number): (number, data_url)
                for number, data_url in generated.items()
            }
            for future in as_completed(futures):
                number, data_url = futures[future]
                reviewed.append({"candidate": number, "data_url": data_url, "review": future.result()})
        reviewed.sort(key=lambda item: int((item.get("review") or {}).get("score") or 0), reverse=True)
        approved = [item for item in reviewed if (item.get("review") or {}).get("decision") == "approve"]
        # If the strongest candidate is visually faithful and only copy/factual
        # wording failed, repair the strategy and send the same image through a
        # fresh independent review. Never repair around a visual-fidelity error.
        if not approved and reviewed:
            repairable = next(
                (
                    item for item in reviewed
                    if not ((item.get("review") or {}).get("visual_errors") or [])
                    and not ((item.get("review") or {}).get("source_product_differences") or [])
                    and not ((item.get("review") or {}).get("image_text_errors") or [])
                    and not ((item.get("review") or {}).get("headline_logic_errors") or [])
                ),
                None,
            )
            if repairable:
                repaired_strategy = repair_strategy(product, strategy, repairable.get("review") or {}, config)
                repaired_review = review_candidate(
                    product, repaired_strategy, repairable["data_url"], config, int(repairable["candidate"]),
                )
                repairable["review"] = repaired_review
                repairable["copy_repaired"] = True
                strategy = repaired_strategy
                repo.update_post(post["id"], strategy=strategy)
                reviewed.sort(key=lambda item: int((item.get("review") or {}).get("score") or 0), reverse=True)
                approved = [item for item in reviewed if (item.get("review") or {}).get("decision") == "approve"]
        history.append({"attempt": attempt_number, "kind": "generation", "candidates": [
            {"candidate": item["candidate"], **(item.get("review") or {})} for item in reviewed
        ]})
        # Spend a remaining attempt correcting the strongest design with BOTH
        # the original reference and rejected poster, then independently review it.
        if not approved and reviewed and attempt_number < max_attempts:
            candidate = reviewed[0]
            findings = candidate.get("review") or {}
            # An image repair keeps the printed copy, so it cannot fix an illogical headline.
            if (any(findings.get(key) for key in ("source_product_differences", "visual_errors", "image_text_errors"))
                    and not findings.get("headline_logic_errors")):
                attempt_number += 1
                repo.update_post(post["id"], attempts=attempt_number)
                try:
                    repaired_image = repair_candidate(product, strategy, candidate["data_url"], findings, config)
                    repaired_review = review_candidate(product, strategy, repaired_image, config, int(candidate["candidate"]))
                    history.append({"attempt": attempt_number, "kind": "targeted_image_repair", "model": (config.get("image_repair_model") if config.get("image_provider") == "openai" and config.get("image_repair_model") not in (None, "same") else image_generator_status(config)["model"]), "candidates": [
                        {"candidate": candidate["candidate"], **repaired_review}
                    ]})
                    candidate.update({"data_url": repaired_image, "review": repaired_review, "image_repaired": True})
                    reviewed.sort(key=lambda item: int((item.get("review") or {}).get("score") or 0), reverse=True)
                    approved = [item for item in reviewed if (item.get("review") or {}).get("decision") == "approve"]
                except Exception as repair_error:
                    history.append({"attempt": attempt_number, "kind": "targeted_image_repair", "error": _safe_error(repair_error)})
                    # Preserve the original rejection if a paid edit fails.
        history = history[-max_attempts:]
        if not approved or manual_post_id:
            strongest_review = dict((reviewed[0].get("review") or {}) if reviewed else {})
            review_summary = {**strongest_review, "selected_candidate": None, "attempt_history": history, "candidates": [
                {"candidate": x["candidate"], **(x.get("review") or {})} for x in reviewed
            ]}
            # Private drafts are returned only by the authenticated single-post review API.
            assets = [{"candidate": item["candidate"], "selected": False,
                       "draft_data_url": item["data_url"], "review": item["review"],
                       "image_repaired": bool(item.get("image_repaired")),
                       "image_generator": image_generator_status(config)} for item in reviewed]
            post = repo.update_post(post["id"], status="needs_review" if manual_post_id else "rejected", review=review_summary, assets=assets)
            return {"run": repo.refresh_run_progress(run_id), "post": post}
        winner_number = int(approved[0]["candidate"])
        assets: list[dict[str, Any]] = []
        for item in sorted(reviewed, key=lambda value: int(value["candidate"])):
            uploaded = None
            if (item.get("review") or {}).get("decision") == "approve":
                raw, mime = data_url_bytes(item["data_url"])
                uploaded = shopify.upload_file_bytes(
                    run.get("store"), filename=_candidate_file_name(post["id"], int(item["candidate"]), mime),
                    content=raw, mime_type=mime, alt_text=strategy.get("alt_text_ar") or product.get("title") or "Product",
                )
                if not uploaded or not uploaded.get("url"):
                    raise RuntimeError("Shopify did not return a hosted image URL.")
            assets.append({
                "candidate": item["candidate"], "selected": int(item["candidate"]) == winner_number,
                "direction": directions[int(item["candidate"]) - 1], "review": item.get("review"),
                "copy_repaired": bool(item.get("copy_repaired")), "image_repaired": bool(item.get("image_repaired")), "shopify": uploaded,
                "image_generator": image_generator_status(config),
            })
        if _animation_due(run.get("store"), config, post["id"]):
            winner_asset = next(asset for asset in assets if asset["selected"])
            winner_asset["animation"] = _animate(run.get("store"), product, strategy, approved[0], config, post["id"])
        winner_review = dict(approved[0].get("review") or {})
        review_summary = {
            **winner_review, "decision": "approve", "selected_candidate": winner_number, "attempt_history": history,
            "candidates": [{"candidate": x["candidate"], **(x.get("review") or {})} for x in reviewed],
        }
        status = "approved" if config.get("live_publish") else "preview_ready"
        post = repo.update_post(post["id"], status=status, assets=assets, review=review_summary)
        return {"run": repo.refresh_run_progress(run_id), "post": post}
    except Exception as error:
        # Keep the actual generated creative if a later review or upload fails.
        # The administrator can inspect and recover it without regenerating it.
        if generated:
            findings = {item["candidate"]: item for item in reviewed}
            retained = [{"candidate": n, "selected": False,
                         "draft_data_url": findings.get(n, {}).get("data_url", url),
                         "review": findings.get(n, {}).get("review", {})} for n, url in sorted(generated.items())]
            post = repo.update_post(post["id"], status="needs_review", assets=retained,
                                    error=_safe_error(error), attempts=attempt_number)
        else:
            post = repo.update_post(post["id"], status="needs_review" if manual_post_id else "failed",
                                    error=_safe_error(error), attempts=attempt_number)
        repo.refresh_run_progress(run_id)
        raise


def prepare_next(store: str | None = None) -> dict[str, Any] | None:
    _require_agency_enabled(repo.get_config(store))
    run = repo.claim_next_run(store)
    if not run:
        return None
    return prepare_one(run["id"])


def _caption(post: dict[str, Any]) -> str:
    strategy = post.get("strategy") or {}
    caption = str(strategy.get("caption_ar") or "").strip()
    product_url = str((post.get("product") or {}).get("url") or "").strip()
    if product_url and product_url not in caption:
        caption = f"{caption}\n\n{product_url}".strip()
    hashtags = [str(x).strip() for x in strategy.get("hashtags") or [] if str(x).strip()]
    if hashtags and not any(tag in caption for tag in hashtags):
        caption = f"{caption}\n\n{' '.join(hashtags)}".strip()
    return caption


def regenerate_for_manual_review(post_id: str) -> dict[str, Any]:
    post = repo.claim_post_action(post_id, {"rejected", "needs_review", "failed"}, "generating")
    return prepare_one(post["run_id"], manual_post_id=post_id)


def manually_approve_and_publish(post_id: str, candidate: int, expected_updated_at: str, admin: str, note: str = "") -> dict[str, Any]:
    post = repo.get_post(post_id)
    asset = next((a for a in (post or {}).get("assets") or [] if a.get("candidate") == candidate), None)
    if not asset or not (asset.get("draft_data_url") or (asset.get("shopify") or {}).get("url")):
        raise RuntimeError("This generated draft was not retained. Generate a replacement and review it first.")
    post = repo.claim_post_action(post_id, {"rejected", "needs_review"}, "manual_approving", expected_updated_at)
    try:
        assets = post["assets"]
        asset = next(a for a in assets if a.get("candidate") == candidate)
        if not (asset.get("shopify") or {}).get("url"):
            raw, mime = data_url_bytes(asset["draft_data_url"])
            asset["shopify"] = shopify.upload_file_bytes(post["store"],
                filename=_candidate_file_name(post_id, candidate, mime), content=raw, mime_type=mime,
                alt_text=post.get("strategy", {}).get("alt_text_ar") or post["product"].get("title") or "Product")
            if not asset["shopify"].get("url"):
                raise RuntimeError("Shopify did not return a hosted image URL. Retry manual approval after upload is available.")
        for item in assets:
            item["selected"] = item["candidate"] == candidate
        review = dict(post.get("review") or {})
        review["manual_approval"] = {"by": admin, "at": datetime.utcnow().isoformat()+"Z", "candidate": candidate,
                                     "note": note[:1000], "ai_decision": (asset.get("review") or {}).get("decision")}
        # Preserve the original AI decision and findings for the audit trail.
        repo.update_post(post_id, assets=assets, review=review, status="publishing", error=None)
    except Exception as error:
        repo.update_post(post_id, status="needs_review", error=_safe_error(error))
        raise
    return publish_post(post_id, force=True, claimed=True, retry_blocked=True)


def publish_post(post_id: str, *, force: bool = False, claimed: bool = False, retry_blocked: bool = False) -> dict[str, Any]:
    post = repo.get_post(post_id)
    if not post:
        raise RuntimeError("Social post not found")
    if repo.canonical_store(post.get("store")) == "sendo":
        raise RuntimeError("Use Sendo's human review queue to approve an Instagram post.")
    config = repo.get_config(post.get("store"))
    if not config.get("live_publish") and not force:
        raise RuntimeError("Live publishing is disabled for this store")
    image_url = delivery.approved_image(post)
    # Facebook keeps the still poster; Instagram gets the reviewed animation as a Reel when there is one.
    video_url = delivery.approved_animation(post)
    if post.get("status") == "published":
        return post
    if not claimed:
        post = repo.claim_post_action(post_id, repo.HANDOFF_STATUSES, "publishing", post["updated_at"])
    if post["status"] != "publishing":
        raise RuntimeError("This post is already processing in a different delivery workflow.")
    caption = _caption(post)
    alt_text = str((post.get("strategy") or {}).get("alt_text_ar") or (post.get("product") or {}).get("title") or "Product")
    store = post["store"]
    platforms = dict(post.get("platforms") or {})
    previous_error = post.get("error") or {}
    errors: dict[str, str] = {}
    paused = set()
    for platform in ("facebook", "instagram"):
        existing = platforms.get(platform) or {}
        if existing.get("id"):
            continue
        if platform == "instagram" and existing.get("managed_by") == "instagram_worker":
            errors[platform] = "Background Instagram delivery is already managing this post."
            paused.add(platform)
            continue
        if existing.get("verification_required"):
            errors[platform] = "Check this destination in Business Suite before sending again."
            paused.add(platform)
            continue
        try:
            if not retry_blocked:
                meta.require_publishing_available(store, platform)
        except Exception as error:
            errors[platform] = str(error)[:1200]
            meta.record_publishing_error(store, platform, error)
            if meta.is_permission_error(error):
                paused.add(platform)
            continue

        # An interrupted final mutation can already be visible on Meta. Record
        # the intent before sending and the receipt before any further work.
        platforms[platform] = {"verification_required": True}
        post = repo.save_delivery_state(post, status="publishing", platforms=platforms, error=previous_error)
        try:
            if platform == "facebook":
                receipt = meta.publish_facebook_image(store, image_url=image_url, caption=caption)
            else:
                receipt = meta.publish_instagram_image(store, image_url=image_url, caption=caption, alt_text=alt_text,
                                                       **({"video_url": video_url} if video_url else {}))
            if not receipt.get("id"):
                raise meta.PublicationUncertain("Meta returned no publication ID. Check the destination in Business Suite.")
        except Exception as error:
            errors[platform] = str(error)[:1200]
            if isinstance(error, meta.PublicationUncertain):
                paused.add(platform)
            else:
                platforms.pop(platform)
                if meta.is_permission_error(error):
                    paused.add(platform)
            post = repo.save_delivery_state(post, status="publishing", platforms=platforms, error=previous_error)
            meta.record_publishing_error(store, platform, error)
        else:
            platforms[platform] = receipt
            post = repo.save_delivery_state(post, status="publishing", platforms=platforms, error=previous_error)
            meta.clear_publishing_block(store, platform)

    complete = all((platforms.get(p) or {}).get("id") for p in ("facebook", "instagram"))
    status = "published" if complete else ("partial" if any(p.get("id") for p in platforms.values()) else "publish_failed")
    return repo.save_delivery_state(post, status=status, platforms=platforms, error={
        "platform_errors": errors, "publish_attempts": int(previous_error.get("publish_attempts") or 0) + 1,
        "auto_retry_paused": set(errors) == paused,
    } if errors else None)


def publish_due(store: str | None, limit: int = 3) -> list[dict[str, Any]]:
    config = repo.get_config(store)
    if not config.get("enabled") or not config.get("live_publish"):
        return []
    results: list[dict[str, Any]] = []
    attempted: list[str] = []
    for _ in range(limit):
        due = repo.claim_due_posts(store, datetime.utcnow(), limit=1, exclude=attempted)
        if not due:
            break
        post = due[0]
        attempted.append(post["id"])
        try:
            results.append(publish_post(post["id"], claimed=True))
        except Exception as error:
            # Only roll back a claim while no publisher checkpoint has moved.
            # Otherwise leave the interrupted send available for reconciliation.
            current = repo.get_post(post["id"])
            if current and current["status"] == "publishing" and current["updated_at"] == post["updated_at"]:
                failed = repo.save_delivery_state(current, status="publish_failed", platforms=current["platforms"],
                    error={**_safe_error(error), "publish_attempts": int((post.get("error") or {}).get("publish_attempts") or 0) + 1})
                results.append(failed)
            elif current:
                results.append({k: current[k] for k in ("id", "status", "platforms")})
    return results


def collect_analytics(store: str | None) -> dict[str, Any]:
    config = repo.get_config(store)
    lookback = int(config.get("analytics_lookback_days") or 30)
    posts = repo.list_posts(store, limit=250, since=datetime.utcnow() - timedelta(days=lookback))
    measured: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for post in posts:
        if post.get("status") not in {"published", "partial"} or not post.get("platforms"):
            continue
        try:
            metrics = meta.collect_post_metrics(store, post.get("platforms") or {})
            current = repo.update_post(post["id"], metrics=metrics)
            if current:
                measured.append(current)
        except Exception as error:
            errors.append({"post_id": str(post.get("id")), "error": str(error)[:500]})
            if post.get("metrics"):
                measured.append(post)
    learning = analyze_learning(measured, config)
    repo.save_learning(store, learning)
    config_tz = _tz(config)
    repo.set_analytics_marker(store, {"local_date": datetime.now(config_tz).date().isoformat(), "updated_at": datetime.utcnow().isoformat() + "Z"})
    return {"measured": len(measured), "errors": errors, "learning": learning}


def dashboard(store: str | None) -> dict[str, Any]:
    config = repo.get_config(store)
    posts = repo.list_posts(store, limit=500, since=datetime.utcnow() - timedelta(days=45))
    runs = repo.list_runs(store, limit=20)
    published = [post for post in posts if post.get("status") == "published"]
    reached = [post for post in published if int(((post.get("metrics") or {}).get("totals") or {}).get("reach") or 0) > 0]
    best = sorted(reached, key=lambda post: float(((post.get("metrics") or {}).get("totals") or {}).get("engagement_rate") or 0), reverse=True)[:5]
    total_reach = sum(int(((post.get("metrics") or {}).get("totals") or {}).get("reach") or 0) for post in published)
    total_interactions = sum(int(((post.get("metrics") or {}).get("totals") or {}).get("interactions") or 0) for post in published)
    local_now = datetime.now(_tz(config))
    rolling_groups = _rolling_groups(config, local_now.date()) if config.get("schedule_mode") == "rolling" else []
    return {
        "config": config,
        "text_generator": openai_connection_status(),
        "image_generator": image_generator_status(config),
        "learning": repo.get_learning(store),
        "runs": runs,
        "posts": posts,
        "best_posts": best,
        "stats": {
            "generated": len(posts), "review_approved": len([p for p in posts if (p.get("review") or {}).get("decision") == "approve"]),
            "published": len(published), "rejected": len([p for p in posts if p.get("status") == "rejected"]),
            "total_reach": total_reach, "total_interactions": total_interactions,
            "engagement_rate": round(total_interactions / total_reach * 100, 2) if total_reach else 0,
        },
        "scheduler": {
            "endpoint": "/api/social-agent/scheduler/tick",
            "last_tick_at": (repo.db.get_app_setting(repo.canonical_store(store), repo.SCHEDULER_MARKER_KEY) or {}).get("at"),
            "instagram_recovery": repo.db.get_app_setting(repo.canonical_store(store), repo.INSTAGRAM_RECOVERY_KEY),
            "secret_configured": bool(os.getenv("SOCIAL_AGENT_SCHEDULER_SECRET", "")),
            "last_analytics": repo.analytics_marker(store),
            "mode": config.get("schedule_mode"),
            "daily_post_count": sum(len(group) for group in rolling_groups),
            "daily_batch_count": len(rolling_groups),
            "catalog_refresh": "before_each_batch" if rolling_groups else "before_each_legacy_batch",
        },
    }


def scheduler_tick(store: str | None = None) -> dict[str, Any]:
    stores = [repo.canonical_store(store)] if store else configured_store_labels()
    output: dict[str, Any] = {"stores": {}, "at": datetime.utcnow().isoformat() + "Z"}
    for store_name in stores:
        config = repo.get_config(store_name)
        repo.db.set_app_setting(store_name, repo.SCHEDULER_MARKER_KEY, {"at": output["at"]})
        item: dict[str, Any] = {"enabled": bool(config.get("enabled")), "queued": [], "prepared": None, "published": [], "analytics": None}
        output["stores"][store_name] = item
        if not config.get("enabled"):
            continue
        local_now = datetime.now(_tz(config))
        if config.get("schedule_mode") == "rolling":
            prepare_before = timedelta(minutes=int(config.get("prepare_minutes_before") or 60))
            interval = timedelta(minutes=int(config.get("post_interval_minutes") or 30))
            for local_day in (local_now.date() - timedelta(days=1), local_now.date()):
                groups = _effective_rolling_groups(store_name, config, local_day)
                for batch_index, group in enumerate(groups):
                    if group[0] - prepare_before <= local_now <= group[-1] + interval:
                        try:
                            item["queued"].append(queue_rolling_batch(store_name, local_day, batch_index))
                        except Exception as error:
                            item.setdefault("errors", []).append({"phase": f"queue_rolling_{batch_index}", **_safe_error(error)})
        else:
            for slot, fallback in (("midday", "14:00"), ("evening", "17:00")):
                slot_value = config.get("midday_time") if slot == "midday" else config.get("evening_time")
                slot_local = datetime.combine(local_now.date(), _parse_hhmm(str(slot_value or ""), fallback), tzinfo=_tz(config))
                opens = slot_local - timedelta(minutes=int(config.get("prepare_minutes_before") or 60))
                closes = (
                    datetime.combine(
                        local_now.date(),
                        _parse_hhmm(str(config.get("evening_end_time") or ""), "23:59"),
                        tzinfo=_tz(config),
                    )
                    if slot == "evening" else slot_local + timedelta(minutes=45)
                )
                if not opens <= local_now <= closes:
                    continue
                try:
                    item["queued"].append(queue_batch(store_name, slot, local_now.date()))
                except Exception as error:
                    item.setdefault("errors", []).append({"phase": f"queue_{slot}", **_safe_error(error)})
        try:
            item["prepared"] = prepare_next(store_name)
        except Exception as error:
            item.setdefault("errors", []).append({"phase": "prepare", **_safe_error(error)})
        try:
            item["published"] = publish_due(store_name, limit=2)
        except Exception as error:
            item.setdefault("errors", []).append({"phase": "publish", **_safe_error(error)})
        marker = repo.analytics_marker(store_name)
        if local_now.hour >= 9 and marker.get("local_date") != local_now.date().isoformat():
            try:
                item["analytics"] = collect_analytics(store_name)
            except Exception as error:
                item.setdefault("errors", []).append({"phase": "analytics", **_safe_error(error)})
    return output
