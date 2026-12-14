"""Sendo's draft queue and Instagram delivery."""
if __name__ == "__main__":
    from app.social_agent.sendo_worker import main
    main()
    raise SystemExit

import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import Column, DateTime, Index, Integer, LargeBinary, String, Text, func, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import deferred

from app import db
from app.social_agent import meta


class SendoDraft(db.Base):
    __tablename__ = "sendo_social_drafts"
    seq = Column(Integer, primary_key=True)
    id = Column(String, unique=True, nullable=False)
    slot = Column(String, unique=True, nullable=False)
    topic_key = Column(String, nullable=False)
    topic_title = Column(String, nullable=False)
    editorial_angle = Column(String)
    status = Column(String, nullable=False, index=True)
    headline = Column(Text)
    caption = Column(Text)
    alt_text = Column(Text)
    image_prompt = Column(Text)
    image = deferred(Column(LargeBinary))
    image_hash = Column(String)
    image_token = Column(String)
    approved_by = Column(String)
    approved_at = Column(DateTime)
    approved_hash = Column(String)
    account_id = Column(String)
    username = Column(String)
    container_id = Column(String)
    submitted_at = Column(DateTime)
    media_id = Column(String)
    permalink = Column(Text)
    attempts = Column(Integer, default=0, nullable=False)
    retry_at = Column(DateTime, index=True)
    error = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    __table_args__ = (
        Index("uq_sendo_social_generating", "status", unique=True,
              sqlite_where=text("status = 'generating'"), postgresql_where=text("status = 'generating'")),
    )


SendoDraft.__table__.create(db.engine, checkfirst=True)
MODEL = "gpt-6.2-sol"
AUTOMATION = "sendo_social_draft_automation"
GENERATION_LEASE = timedelta(minutes=30)
DELIVERY_LEASE = timedelta(minutes=15)
AUTO_PUBLISH_DELAY = timedelta(hours=24)
AUTO_PUBLISH_ACTOR = "sendo:auto-publish"


class Conflict(RuntimeError):
    pass


class AccountUnavailable(RuntimeError):
    pass


def iso(value):
    return value.isoformat() + "Z" if value else None


def public(row):
    return {**{k: getattr(row, k) for k in (
        "id", "topic_key", "topic_title", "editorial_angle", "status", "headline", "caption", "alt_text", "image_prompt",
        "error", "approved_by", "username", "media_id", "permalink")},
        "created_at": iso(row.created_at), "updated_at": iso(row.updated_at),
        "approved_at": iso(row.approved_at), "auto_released": row.approved_by == AUTO_PUBLISH_ACTOR,
        "has_image": bool(row.image_hash)}


def automation():
    from app.social_agent import sendo_schedule
    return {"enabled": sendo_schedule.config()["enabled"],
            "last_check_at": (db.get_app_setting("sendo", sendo_schedule.TICK) or {}).get("at")}


def dashboard():
    from app.social_agent import sendo_connection, sendo_creative, sendo_schedule
    with db.SessionLocal() as session:
        recent = session.query(SendoDraft.seq).order_by(SendoDraft.seq.desc()).limit(100)
        queue = session.query(SendoDraft).filter((SendoDraft.seq.in_(recent)) | (SendoDraft.status == "awaiting_approval"))
        drafts = [public(r) for r in queue.order_by(SendoDraft.seq.desc())]
    parts = sendo_schedule.dashboard_parts(drafts)
    cfg = parts["config"]
    return {**parts, "account": sendo_connection.account_status(), "model": cfg["copy_model"], "reasoning": cfg["copy_reasoning"],
            "cadence": "rolling", "automation": {"enabled": cfg["enabled"], "last_check_at": parts["scheduler"]["last_tick_at"]}, "drafts": drafts,
            "topics": [{"key": t["key"], "title": t["title"]} for t in sendo_creative.TOPICS]}


def generate(*, slot_key=None, settings=None):
    from app.social_agent import sendo_creative as creative, sendo_schedule
    settings = settings or sendo_schedule.config()
    if not settings["enabled"]:
        raise Conflict("Turn the Sendo agency on to prepare drafts.")
    now = datetime.utcnow()
    slot = slot_key or "manual-" + uuid4().hex
    with db.SessionLocal() as session:
        query = session.query(SendoDraft)
        query.filter(SendoDraft.status == "generating", SendoDraft.updated_at < now - GENERATION_LEASE).update(
            {"status": "generation_failed", "error": "Generation was interrupted.", "updated_at": now})
        session.flush()
        active = query.filter_by(status="generating").first()
        if active:
            session.commit()
            return public(active)
        row = query.filter_by(slot=slot).with_for_update().first()
        if row and (row.status != "generation_failed" or row.attempts >= 3):
            session.commit()
            return public(row)
        recent = [public(r) for r in query.filter(SendoDraft.image_hash.isnot(None))
                  .order_by(SendoDraft.seq.desc()).limit(max(20, len(creative.TOPICS) * 2))]
        used = [r["topic_key"] for r in recent]
        topic = next((t for t in creative.TOPICS if t["key"] not in used),
                     max(creative.TOPICS, key=lambda t: used.index(t["key"]) if t["key"] in used else -1))
        if row:
            # A retried slot keeps its topic unless that topic was retired.
            topic = next((t for t in creative.TOPICS if t["key"] == row.topic_key), topic)
            row.topic_key, row.topic_title = topic["key"], topic["title"]
        else:
            row = SendoDraft(id=uuid4().hex, slot=slot, topic_key=topic["key"], topic_title=topic["title"], attempts=0)
            session.add(row)
        row.status, row.error, row.updated_at, row.attempts = "generating", None, now, row.attempts + 1
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            winner = query.filter_by(slot=slot).first() or query.filter_by(status="generating").first()
            if winner:
                return public(winner)
            raise Conflict("Another draft just finished. Refresh the queue.")
        draft_id = row.id
    try:
        result = creative.generate(topic, recent, settings)
        image = result["image_bytes"]
        if not isinstance(image, bytes) or not image.startswith(b"\xff\xd8") or not str(result["caption"]).strip():
            raise ValueError("The generated draft has no usable JPEG or caption.")
        values = {k: result[k] for k in ("headline", "caption", "alt_text", "image_prompt")}
        values.update(status="awaiting_approval", image=image, image_hash=hashlib.sha256(image).hexdigest(),
                      editorial_angle=result.get("editorial_angle"), attempts=0)
    except Exception as exc:
        # SDK exception payloads can include request or provider details.
        message = f"Draft generation failed ({type(exc).__name__})."
        if isinstance(exc, ValueError) and str(exc).startswith("Sendo "):
            message = str(exc)[:650]
        values = {"status": "generation_failed", "error": message}
    with db.SessionLocal() as session:
        session.query(SendoDraft).filter_by(id=draft_id, status="generating", updated_at=now).update(
            {**values, "updated_at": datetime.utcnow()}, synchronize_session=False)
        session.commit()
        return public(session.query(SendoDraft).filter_by(id=draft_id).one())


def image_for(draft_id, token=None):
    with db.SessionLocal() as session:
        row = session.query(SendoDraft).filter_by(id=draft_id).first()
        if not row or not row.image_hash:
            return None
        if token is not None and (
            not row.approved_at or not row.image_token or not hmac.compare_digest(row.image_token, token)
            or row.status not in {"approved", "publishing", "verifying", "publish_failed"}
        ):
            return None
        return row.image


def _digest(row, *, account_id=None, username=None):
    data = [row.id, row.image_hash, row.caption, row.alt_text, account_id or row.account_id, username or row.username]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def _reviewed_row(session, draft_id, revision):
    row = session.query(SendoDraft).filter_by(id=draft_id).with_for_update().first()
    if not row:
        raise LookupError("Draft not found.")
    if revision != iso(row.updated_at):
        raise Conflict("The draft changed. Refresh and review the current version.")
    return row


def _claim(session, row, **updates):
    # Compare-and-swap in addition to the PostgreSQL row lock, so concurrent
    # review and delivery also serialize on installations backed by SQLite.
    updates["updated_at"] = datetime.utcnow()
    changed = session.query(SendoDraft).filter_by(
        id=row.id, status=row.status, updated_at=row.updated_at,
    ).update(updates, synchronize_session=False)
    if not changed:
        raise Conflict("Another request already changed this draft.")
    session.commit()
    session.refresh(row)


def reject(draft_id, revision):
    with db.SessionLocal() as session:
        row = _reviewed_row(session, draft_id, revision)
        if row.status != "awaiting_approval":
            raise Conflict("Only a draft awaiting approval can be rejected.")
        _claim(session, row, status="rejected")
        return public(row)


CAPTION_LIMIT = 2200  # Instagram's caption limit


def revise(draft_id, revision, caption):
    """Replace the caption of a draft awaiting approval. The image and its headline stay as reviewed."""
    caption = (caption or "").strip()
    if not caption:
        raise ValueError("Enter a caption.")
    if len(caption) > CAPTION_LIMIT:
        raise ValueError(f"Instagram captions are limited to {CAPTION_LIMIT} characters.")
    with db.SessionLocal() as session:
        row = _reviewed_row(session, draft_id, revision)
        if row.status != "awaiting_approval":
            raise Conflict("Only a draft awaiting approval can be edited.")
        _claim(session, row, caption=caption)
        return public(row)


def approve(draft_id, revision, username, actor):
    from app.social_agent import sendo_connection
    account = sendo_connection.account_status()
    if not account.get("ready") or not account.get("id") or account.get("username") != username:
        raise AccountUnavailable("The selected Sendo Instagram account is unavailable or changed.")
    with db.SessionLocal() as session:
        row = _reviewed_row(session, draft_id, revision)
        changes = {"retry_at": None}
        if row.status == "awaiting_approval":
            if not row.image_hash or not row.caption:
                raise Conflict("The draft is incomplete.")
            changes.update(account_id=str(account["id"]), username=username, approved_by=actor,
                           approved_at=datetime.utcnow(), image_token=secrets.token_urlsafe(32), status="approved")
            changes["approved_hash"] = _digest(row, account_id=changes["account_id"], username=username)
        elif row.status not in {"approved", "publish_failed", "verifying"} or row.account_id != str(account["id"]):
            raise Conflict("This draft cannot be sent to the selected account.")
        _claim(session, row, **changes)
    return deliver(draft_id)


def _public_image_url(draft_id, token):
    origin = (os.getenv("SENDO_PUBLIC_ORIGIN") or "https://pt.chattbase.site").rstrip("/")
    return f"{origin}/api/social-agent/sendo/media/{draft_id}/{token}.jpg"


def deliver(draft_id):
    from app.social_agent import sendo_connection
    now = datetime.utcnow()
    with db.SessionLocal() as session:
        row = session.query(SendoDraft).filter_by(id=draft_id).with_for_update().one()
        stale = row.status == "publishing" and row.updated_at < now - DELIVERY_LEASE
        if row.status not in {"approved", "publish_failed", "verifying"} and not stale:
            return public(row)
        if row.retry_at and row.retry_at > now:
            return public(row)
        if not (row.approved_at and row.approved_by and row.approved_hash == _digest(row)):
            raise Conflict("The image, caption and destination must match the approved version.")
        _claim(session, row, status="publishing", retry_at=None, attempts=row.attempts + 1)
        target, username, caption, alt_text = row.account_id, row.username, row.caption, row.alt_text
        container, submitted = row.container_id, row.submitted_at
        image_url = _public_image_url(row.id, row.image_token)
        attempts = row.attempts
        lease = row.updated_at

    def checkpoint(**values):
        nonlocal lease
        with db.SessionLocal() as session:
            updated = datetime.utcnow()
            changed = session.query(SendoDraft).filter_by(id=draft_id, status="publishing", updated_at=lease).update(
                {**values, "updated_at": updated}, synchronize_session=False)
            if not changed:
                raise Conflict("Delivery ownership changed.")
            session.commit()
            lease = updated
            return public(session.query(SendoDraft).filter_by(id=draft_id).one())

    def wait(status, message, minutes, **fields):
        return checkpoint(status=status, error=message, retry_at=datetime.utcnow() + timedelta(minutes=minutes), **fields)

    try:
        account = sendo_connection.account_status()
        if not account.get("ready") or str(account.get("id")) != target or account.get("username") != username:
            return wait("publish_failed", "Reconnect the approved Sendo Instagram account.", 60)
        cfg = meta._page_credentials("sendo")
        if cfg["page_id"] != str(account["page_id"]) or meta._instagram_id(cfg) != target:
            return wait("publish_failed", "The configured Instagram destination changed.", 60)
        if submitted:
            receipt = meta.find_instagram_receipt("sendo", caption, submitted - timedelta(minutes=2))
            if receipt:
                # Verify ownership of the matched media using the pinned account.
                media = meta._call("GET", cfg, str(receipt["id"]), {"fields": "id,username,caption,permalink"})
                if media.get("username") == username and media.get("caption") == caption:
                    return checkpoint(status="published", media_id=media["id"], permalink=media.get("permalink"),
                                      error=None, image_token=None)
            return wait("verifying", "Checking Instagram for the submitted post.", 15)
        if not container:
            result = meta._call("POST", cfg, f"{target}/media",
                                {"image_url": image_url, "caption": caption, "alt_text": alt_text[:1000]})
            container = str(result.get("id") or "")
            if not container:
                raise RuntimeError("Missing media container.")
            checkpoint(container_id=container)
        state = meta._call("GET", cfg, container, {"fields": "status_code"}).get("status_code")
        if state in {"ERROR", "EXPIRED"}:
            return wait("publish_failed", "Instagram could not process the image. A new upload will be tried.", 15, container_id=None)
        if state != "FINISHED":
            return wait("approved", "Instagram is processing the approved image.", 2)
        submitted = datetime.utcnow()
        checkpoint(submitted_at=submitted)
        try:
            result = meta._call("POST", cfg, f"{target}/media_publish", {"creation_id": container}, publishing=True)
        except meta._MetaAPIError as exc:
            return wait("publish_failed", f"Instagram declined the submission (code {exc.code}).", 15, submitted_at=None)
        if not result.get("id"):
            return wait("verifying", "Instagram has not returned a publication receipt.", 5)
        return checkpoint(status="published", media_id=str(result["id"]), error=None, image_token=None)
    except Conflict:
        raise
    except Exception as exc:
        return wait("verifying" if submitted else "publish_failed",
                    f"Checking Instagram after a delivery error ({type(exc).__name__}).",
                    min(180, 5 * 2 ** min(attempts, 5)))


def _release_overdue(now):
    from app.social_agent import sendo_connection

    with db.SessionLocal() as session:
        row = session.query(SendoDraft.id, SendoDraft.updated_at).filter(
            SendoDraft.status == "awaiting_approval",
            SendoDraft.created_at <= now - AUTO_PUBLISH_DELAY,
            SendoDraft.approved_at.is_(None),
            SendoDraft.media_id.is_(None),
            SendoDraft.submitted_at.is_(None),
            SendoDraft.image_hash.isnot(None),
            SendoDraft.image.isnot(None),
            func.length(func.trim(SendoDraft.caption)).between(1, CAPTION_LIMIT),
        ).order_by(SendoDraft.created_at, SendoDraft.seq).first()
    if not row:
        return None
    try:
        return approve(row.id, iso(row.updated_at), sendo_connection.INSTAGRAM_USERNAME, AUTO_PUBLISH_ACTOR)
    except (AccountUnavailable, Conflict):
        # A connection change or a concurrent edit/review is picked up on the next tick.
        return None


def deliver_next(*, now=None):
    from app.social_agent import sendo_schedule

    now = now or datetime.utcnow()
    settings = sendo_schedule.config()
    auto_publish = settings["enabled"] and settings["auto_publish_after_24h"]
    with db.SessionLocal() as session:
        queue = session.query(SendoDraft.id).filter(
            SendoDraft.approved_at.isnot(None), SendoDraft.approved_by.isnot(None),
            (SendoDraft.retry_at.is_(None)) | (SendoDraft.retry_at <= now),
            SendoDraft.status.in_(["approved", "verifying", "publish_failed"]) |
            ((SendoDraft.status == "publishing") & (SendoDraft.updated_at < now - DELIVERY_LEASE))
        )
        if not auto_publish:
            # Continue checking receipts for submissions already sent to Instagram.
            queue = queue.filter((SendoDraft.approved_by != AUTO_PUBLISH_ACTOR) | SendoDraft.submitted_at.isnot(None))
        row = queue.order_by(SendoDraft.approved_at).first()
    if row:
        return deliver(row.id)
    return _release_overdue(now) if auto_publish else None


