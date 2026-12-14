"""Rolling Sendo production batches and publishing settings."""
import json
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import Column, DateTime, Integer, String, Text
from sqlalchemy.exc import IntegrityError

from app import db
from app.social_agent import sendo, service


CONFIG = "sendo_rolling_config_v1"
TICK = "sendo_rolling_tick_v1"
INSIGHTS = "sendo_instagram_insights_v1"
DEFAULTS = {"timezone": "Africa/Casablanca", "posting_window_start": "11:00", "posting_window_end": "00:00",
            "post_interval_minutes": 30, "batch_size": 5, "prepare_minutes_before": 60,
            "auto_publish_after_24h": False}
LOCKED = {"schedule_mode": "rolling", "live_publish": False, "ai_review_enabled": False}


class SendoBatch(db.Base):
    __tablename__ = "sendo_production_batches"
    id = Column(String, primary_key=True)
    day = Column(String, nullable=False, index=True)
    batch_index = Column(Integer, nullable=False)
    slots_json = Column(Text, nullable=False)
    # The unique date makes Start now idempotent across repeated requests.
    start_day = Column(String, unique=True)
    shift_seconds = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


SendoBatch.__table__.create(db.engine, checkfirst=True)


def config():
    from app.social_agent import sendo_settings
    legacy = db.get_app_setting("sendo", sendo.AUTOMATION) or {}
    return {**DEFAULTS, **sendo_settings.DEFAULTS, "enabled": legacy.get("enabled", True),
            **sendo_settings.upgrade_saved(db.get_app_setting("sendo", CONFIG) or {}), **LOCKED}


def configure(patch):
    from app.social_agent import sendo_settings
    current = config()
    if set(patch) - current.keys() or any(k in patch and patch[k] != v for k, v in LOCKED.items()):
        raise ValueError("Unknown or locked Sendo setting.")
    current.update(patch)
    for key, low, high in (("post_interval_minutes", 2, 60), ("batch_size", 1, 5), ("prepare_minutes_before", 15, 180)):
        if type(current[key]) is not int or not low <= current[key] <= high:
            raise ValueError(f"{key} must be an integer between {low} and {high}.")
    if not isinstance(current["enabled"], bool):
        raise ValueError("Agency enabled must be true or false.")
    if not isinstance(current["auto_publish_after_24h"], bool):
        raise ValueError("Automatic publishing must be true or false.")
    try:
        ZoneInfo(current["timezone"])
        for key in ("posting_window_start", "posting_window_end"):
            clock = time.fromisoformat(current[key])
            if clock.strftime("%H:%M") != current[key]:
                raise ValueError()
    except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
        raise ValueError("Choose a valid timezone and use HH:MM for the posting window.") from exc
    current.update(sendo_settings.validate_settings({k: current[k] for k in sendo_settings.DEFAULTS}))
    db.set_app_setting("sendo", CONFIG, current)
    return current


def utcnow():
    return datetime.now(timezone.utc)


def _at(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _key(day, idx):
    return f"sendo:{day}:rolling:{idx:02d}"


def _draft_slot(key, position):
    return f"{key}/{position}"


def _groups(cfg, day, session):
    groups = service._rolling_groups(cfg, day)
    existing = session.query(SendoBatch).filter_by(day=day.isoformat()).order_by(SendoBatch.batch_index).all()
    shift = 0
    committed_end = None
    for batch in existing:
        while len(groups) <= batch.batch_index:
            groups.append([])
        times = [_at(slot["at"]) for slot in json.loads(batch.slots_json)]
        groups[batch.batch_index] = times
        if batch.start_day:
            shift = batch.shift_seconds
        if times:
            committed_end = max(times) if not committed_end else max(committed_end, *times)
    if existing:
        for i in range(existing[-1].batch_index + 1, len(groups)):
            times = [v + timedelta(seconds=shift) for v in groups[i]]
            groups[i] = [v for v in times if committed_end is None or v > committed_end]
    return groups


def _choices(session, cfg, now):
    today = now.astimezone(ZoneInfo(cfg["timezone"])).date()
    choices = []
    for day in (today - timedelta(days=1), today, today + timedelta(days=1)):
        for i, times in enumerate(_groups(cfg, day, session)):
            if times:
                choices.append((day, i, times))
    return choices


def _active(choice, cfg, now):
    times = choice[2]
    return times[0] - timedelta(minutes=cfg["prepare_minutes_before"]) <= now < times[-1] + timedelta(minutes=cfg["post_interval_minutes"])


def _queue(session, choice, now):
    day, idx, times = choice
    key = _key(day, idx)
    row = session.get(SendoBatch, key)
    if row:
        return row
    # On activation/resume, keep future slots in the current group. Never bill
    # for a day's missed drafts in a catch-up burst.
    slots = [{"at": _iso(t), "skipped": t < now - timedelta(minutes=5)} for t in times]
    if all(s["skipped"] for s in slots):
        return None
    row = SendoBatch(id=key, day=str(day), batch_index=idx, slots_json=json.dumps(slots))
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        row = session.get(SendoBatch, key)
        if not row:
            raise
    return row


def _drafts(session, key):
    return {r.slot: r for r in session.query(sendo.SendoDraft).filter(sendo.SendoDraft.slot.startswith(key + "/"))}


def _run(row, drafts):
    slots = []
    for i, slot in enumerate(json.loads(row.slots_json)):
        draft = drafts.get(_draft_slot(row.id, i))
        slots.append({"position": i, "scheduled_for": slot["at"], "draft_id": draft.id if draft else None,
                      "status": draft.status if draft else ("skipped" if slot["skipped"] else "queued"),
                      "topic_title": draft.topic_title if draft else None})
    active = [s for s in slots if s["status"] != "skipped"]
    finished = sum(s["status"] not in {"generating", "queued", "generation_failed"} for s in active)
    if any(s["status"] == "generating" for s in active):
        status = "preparing"
    elif finished == len(active):
        status = "completed"
    elif all(s["status"] != "queued" for s in active) and any(s["status"] == "generation_failed" for s in active):
        status = "generation_failed"
    else:
        status = "running" if finished else "queued"
    return {"id": row.id, "slot": "rolling", "status": status, "target_count": len(active),
            "completed_count": finished, "slots": slots, "created_at": sendo.iso(row.created_at),
            "context": {"local_date": row.day, "batch_index": row.batch_index,
                        "scheduled_for": [s["scheduled_for"] for s in slots], "start_now_date": row.start_day}}


def _prepare(key, cfg, tick_time=None):
    with db.SessionLocal() as session:
        row = session.query(SendoBatch).filter_by(id=key).with_for_update().one()
        drafts = _drafts(session, key)
        items = json.loads(row.slots_json)
        if tick_time is not None:
            for i, item in enumerate(items):
                if _draft_slot(key, i) not in drafts and _at(item["at"]) < tick_time - timedelta(minutes=5):
                    item["skipped"] = True
            row.slots_json = json.dumps(items)
        slots = [_draft_slot(key, i) for i, s in enumerate(items) if not s["skipped"]]
        pending = [slot for slot in slots if slot not in drafts]
        interrupted = [slot for slot in slots if slot in drafts and
                       (drafts[slot].status == "generation_failed" and drafts[slot].attempts < 3 or
                        drafts[slot].status == "generating" and drafts[slot].updated_at < datetime.utcnow() - sendo.GENERATION_LEASE)]
        target = next(iter(pending + interrupted), None)
        before = _run(row, drafts)
        session.commit()
    if not target:
        return {"run": before, "post": None}
    sendo.generate(slot_key=target, settings=cfg)
    with db.SessionLocal() as session:
        drafts = _drafts(session, key)
        result = drafts.get(target)
        return {"run": _run(session.get(SendoBatch, key), drafts), "post": sendo.public(result) if result else None}


def _start(session, row, cfg, now):
    existing = session.query(SendoBatch).filter_by(start_day=row.day).first()
    if existing:
        return existing, True
    interval = timedelta(minutes=cfg["post_interval_minutes"])
    drafts = _drafts(session, row.id)
    slots = json.loads(row.slots_json)
    pending = [s for i, s in enumerate(slots) if not s["skipped"] and _draft_slot(row.id, i) not in drafts]
    if not pending:
        return row, True
    delta = now - _at(pending[0]["at"])
    for i, slot in enumerate(pending):
        slot["at"] = _iso(now + i * interval)
    row.start_day, row.shift_seconds, row.slots_json = row.day, max(0, int(delta.total_seconds())), json.dumps(slots)
    if delta.total_seconds() > 0:
        following = session.query(SendoBatch).filter(SendoBatch.day == row.day, SendoBatch.batch_index > row.batch_index).with_for_update()
        for entry in following:
            items = json.loads(entry.slots_json)
            started = _drafts(session, entry.id)
            for i, item in enumerate(items):
                if _draft_slot(entry.id, i) not in started and not item["skipped"]:
                    item["at"] = _iso(_at(item["at"]) + delta)
            entry.slots_json = json.dumps(items)
    return row, False


def operate(action, *, now=None):
    now = now or utcnow()
    cfg = config()
    empty = {"run": None, "post": None}
    if action == "tick":
        db.set_app_setting("sendo", TICK, {"at": _iso(now)})
    if not cfg["enabled"]:
        if action == "tick":
            return empty
        raise sendo.Conflict("Turn the Sendo agency on to prepare drafts.")
    with db.SessionLocal() as session:
        choices = _choices(session, cfg, now)
        active = [c for c in choices if _active(c, cfg, now)]
        available = [c for c in active if c[2][-1] >= now - timedelta(minutes=5)]
        today = now.astimezone(ZoneInfo(cfg["timezone"])).date()
        if action == "start-now":
            # A second click remains attached to the first batch for this day.
            day = available[0][0] if available else today
            already = session.query(SendoBatch).filter_by(start_day=str(day)).first()
            if already:
                return {"run": _run(already, _drafts(session, already.id)), "post": None, "already_started": True}
        if action in {"batches", "start-now"}:
            # As in the shared rolling scheduler, Queue current can open the
            # next overlapping batch. Start now prefers the earliest unfinished.
            if action == "batches":
                chosen = next((c for c in reversed(available) if not session.get(SendoBatch, _key(*c[:2]))),
                              available[-1] if available else None)
            else:
                chosen = None
                for c in available:
                    batch = session.get(SendoBatch, _key(*c[:2]))
                    if not batch or _run(batch, _drafts(session, batch.id))["status"] != "completed":
                        chosen = c
                        break
            chosen = chosen or next((c for c in choices if c[2][0] > now), None)
            if not chosen:
                return empty
            row = _queue(session, chosen, now)
            if row is None:
                return empty
            if action == "start-now":
                row = session.query(SendoBatch).filter_by(id=row.id).with_for_update().one()
                row, already_started = _start(session, row, cfg, now)
                if already_started:
                    return {"run": _run(row, _drafts(session, row.id)), "post": None, "already_started": True}
            keys = [row.id]
        else:
            if action == "tick":
                for c in available:
                    _queue(session, c, now)
            # Create next may prepare a manually queued upcoming batch early.
            rows = session.query(SendoBatch).filter(SendoBatch.day >= str(today - timedelta(days=1))).order_by(SendoBatch.day, SendoBatch.batch_index)
            keys = [r.id for r in rows if _at(json.loads(r.slots_json)[-1]["at"]) +
                    timedelta(minutes=cfg["post_interval_minutes"]) > now and
                    (action == "prepare-next" or _at(json.loads(r.slots_json)[0]["at"]) -
                     timedelta(minutes=cfg["prepare_minutes_before"]) <= now)]
        session.commit()
    for key in keys:
        result = _prepare(key, cfg, tick_time=now if action == "tick" else None)
        if result["post"] or action in {"batches", "start-now"}:
            return result
    if action == "tick":
        zone = ZoneInfo(cfg["timezone"])
        last = (db.get_app_setting("sendo", INSIGHTS) or {}).get("at")
        if now.astimezone(zone).hour >= 9 and (not last or _at(last).astimezone(zone).date() < today):
            collect_insights()
    return empty


def dashboard_parts(drafts):
    cfg, now = config(), utcnow()
    local_day = now.astimezone(ZoneInfo(cfg["timezone"])).date()
    groups = service._rolling_groups(cfg, local_day)
    measured = db.get_app_setting("sendo", INSIGHTS) or {}
    metrics = measured.get("posts", {})
    with db.SessionLocal() as session:
        rows = session.query(SendoBatch).order_by(SendoBatch.day.desc(), SendoBatch.batch_index.desc()).limit(24).all()
        runs = [_run(r, _drafts(session, r.id)) for r in rows]
        times = {s["draft_id"]: s["scheduled_for"] for run in runs for s in run["slots"] if s["draft_id"]}
        cutoff = datetime.utcnow() - timedelta(days=45)
        history = session.query(sendo.SendoDraft).filter(sendo.SendoDraft.created_at >= cutoff).all()
    for draft in drafts:
        draft.update(scheduled_for=times.get(draft["id"]), metrics=metrics.get(draft["id"]))
    posts = [sendo.public(r) for r in history]
    best = sorted(({**p, "metrics": metrics[p["id"]]} for p in posts if p["id"] in metrics),
                  key=lambda p: p["metrics"]["reach"], reverse=True)
    reach = sum(p["metrics"]["reach"] for p in best)
    interactions = sum(p["metrics"]["interactions"] for p in best)
    stats = {"generated": sum(p["has_image"] for p in posts),
             "review_approved": sum(bool(p["approved_at"]) and not p["auto_released"] for p in posts),
             "awaiting_approval": sum(p["status"] == "awaiting_approval" for p in posts),
             "published": sum(bool(p["media_id"]) for p in posts), "rejected": sum(p["status"] == "rejected" for p in posts),
             "measured_posts": len(best), "total_reach": reach if best else None,
             "total_interactions": interactions if best else None, "engagement_rate": round(100 * interactions / reach, 2) if reach else None}
    return {"config": cfg, "runs": runs, "stats": stats, "best_posts": best[:5],
            "learning": {"sample_size": len(best), "winning_patterns": [], "next_rules": [],
                         "summary": (f"The highest measured reach is for {best[0]['topic_title']}." if best else
                                     "Insights appear after a post is published and measured.")},
            "scheduler": {"mode": "rolling", "daily_post_count": sum(map(len, groups)), "daily_batch_count": len(groups),
                          "last_tick_at": (db.get_app_setting("sendo", TICK) or {}).get("at"), "last_analytics": measured.get("at")}}


def collect_insights():
    from app.social_agent import meta
    with db.SessionLocal() as session:
        published = session.query(sendo.SendoDraft.id, sendo.SendoDraft.media_id).filter(
            sendo.SendoDraft.status == "published", sendo.SendoDraft.media_id.isnot(None),
            sendo.SendoDraft.created_at >= datetime.utcnow() - timedelta(days=45)).all()
    existing = (db.get_app_setting("sendo", INSIGHTS) or {}).get("posts", {})
    metrics = {}
    for post_id, media_id in published:
        if post_id in existing:
            metrics[post_id] = existing[post_id]
        try:
            record = meta.collect_post_metrics("sendo", {"instagram": {"id": media_id}})
        except RuntimeError:
            continue
        ig = record.get("instagram") or {}
        if "reach" in ig:
            metrics[post_id] = {"reach": ig["reach"], "interactions": ig.get("interactions", 0),
                                "engagement_rate": record["totals"]["engagement_rate"]}
    result = {"at": _iso(utcnow()), "posts": metrics}
    db.set_app_setting("sendo", INSIGHTS, result)
    return {"measured": len(metrics), "at": result["at"]}
