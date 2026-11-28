"""Run the shared batch queue against a native vendor's Sendo catalog."""

import asyncio
import base64
import hashlib
import hmac
import json
import logging

from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, BackgroundTasks, HTTPException
from sqlalchemy.exc import IntegrityError

from app import db
from app.auth_gate import _secret
from app.sendo_wholesale import SESSION_SECONDS, read_vendor_session, seller_id, vendor_json
from app.sendo_wholesale_media import analyze_photo, generate_photo, native_draft, owned_photo
from app.sendo_wholesale_workspace import SendoToken
from app.wholesale_batches import Batch, BatchRequest, _checkpoint, _heartbeat, _validate_shared, _view, run_batch


router = APIRouter(prefix="/api/wholesale/sendo/workspace/product-batches", tags=["sendo-wholesale"])
log = logging.getLogger(__name__)


def token_box() -> Fernet:
    key = hmac.digest(_secret(), b"pto-sendo-wholesale-batch-v1", "sha256")
    return Fernet(base64.urlsafe_b64encode(key))


def with_token(payload: dict, token: str) -> str:
    return json.dumps({**payload, "vendor_grant": token_box().encrypt(token.encode()).decode()}, sort_keys=True)


@router.post("")
async def create_batch(req: BatchRequest, token: SendoToken, background: BackgroundTasks):
    identity, _ = await read_vendor_session(token)
    vendor = seller_id(identity)
    try:
        shared = _validate_shared(req.shared, {"store_type": "general"})
    except (ValueError, TypeError) as error:
        raise HTTPException(422, str(error)) from error
    images = [image.model_dump() for image in req.images]
    for image in images:
        owned_photo(identity, image["image_url"])
    if len({image["image_url"] for image in images}) != len(images):
        raise HTTPException(422, "The same image appears more than once")

    payload = {"shared": shared, "images": images}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    batch_id = hashlib.sha256(f"{vendor}:{req.request_id}".encode()).hexdigest()[:32]
    with db.SessionLocal() as session:
        row = session.get(Batch, batch_id)
        if row is None:
            row = Batch(id=batch_id, vendor_id=vendor, fingerprint=digest, payload=with_token(payload, token),
                        items=json.dumps([{**image, "status": "queued"} for image in images]))
            session.add(row)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                row = session.get(Batch, batch_id)
        if row is None or row.vendor_id != vendor or row.fingerprint != digest:
            raise HTTPException(409, "This submission already exists with different inputs")
        result = _view(row)
    background.add_task(run_batch, batch_id)
    return {"data": result}


@router.get("")
async def list_batches(token: SendoToken, background: BackgroundTasks):
    identity, _ = await read_vendor_session(token)
    vendor = seller_id(identity)
    with db.SessionLocal() as session:
        rows = session.query(Batch).filter_by(vendor_id=vendor).order_by(Batch.created_at.desc()).limit(10).all()
        resumed = []
        for row in rows:
            if row.status == "awaiting_sign_in":
                changed = session.query(Batch).filter_by(id=row.id, status="awaiting_sign_in").update({
                    "payload": with_token(json.loads(row.payload), token), "status": "queued",
                    "lease": None, "lease_until": None,
                })
                if changed:
                    resumed.append(row.id)
        session.commit()
        result = [_view(row) for row in rows]
    for batch_id in resumed:
        background.add_task(run_batch, batch_id)
    return {"data": result}


@router.post("/{batch_id}/retry")
async def retry_batch(batch_id: str, token: SendoToken, background: BackgroundTasks):
    identity, _ = await read_vendor_session(token)
    vendor = seller_id(identity)
    with db.SessionLocal() as session:
        row = session.get(Batch, batch_id)
        if row is None or row.vendor_id != vendor:
            raise HTTPException(404, "Batch not found")
        if row.status not in ("completed_with_errors", "awaiting_sign_in"):
            raise HTTPException(409, "Wait for the batch to finish")
        items = json.loads(row.items)
        for item in items:
            if item["status"] in ("failed", "creating", "analyzing"):
                item.update(status="queued")
                item.pop("error", None)
        changed = session.query(Batch).filter_by(id=batch_id, status=row.status).update({
            "items": json.dumps(items), "payload": with_token(json.loads(row.payload), token),
            "status": "queued", "lease": None, "lease_until": None,
        })
        session.commit()
        if not changed:
            raise HTTPException(409, "This batch is already being retried")
        result = _view(row)
    background.add_task(run_batch, batch_id)
    return {"data": result}


def finish(batch_id, lease, items, payload, status):
    # Remove the vendor session as soon as the queue finishes or is paused.
    # The active seller can provide a new session through the normal sign-in.
    payload.pop("vendor_grant", None)
    with db.SessionLocal() as session:
        changed = session.query(Batch).filter_by(id=batch_id, lease=lease).update({
            "status": status, "items": json.dumps(items), "payload": json.dumps(payload),
            "lease": None, "lease_until": None,
        })
        session.commit()
        if not changed:
            raise RuntimeError("Batch processing lease expired")


async def run_claimed_batch(batch_id, lease, vendor, payload, items):
    heartbeat = asyncio.create_task(_heartbeat(batch_id, lease))
    try:
        try:
            token = token_box().decrypt(payload.get("vendor_grant", "").encode(), ttl=SESSION_SECONDS).decode()
        except InvalidToken:
            finish(batch_id, lease, items, payload, "awaiting_sign_in")
            return

        for index, item in enumerate(items):
            if item["status"] not in ("queued", "analyzing", "creating"):
                continue
            try:
                identity, _ = await read_vendor_session(token)
                if seller_id(identity) != vendor:
                    raise HTTPException(401, "Vendor credentials changed")
                item["status"] = "analyzing"
                _checkpoint(batch_id, lease, items)

                shared = payload["shared"]
                ai = await analyze_photo(identity, item["image_url"], shared["store_type"], shared)
                generated = await generate_photo(identity, item["image_url"])
                details = {
                    **shared, "title": ai.get("title"), "description": ai.get("description") or ". ".join(ai.get("benefits") or []),
                    "segment": ai.get("segment"), "season": ai.get("season"), "collection": ai.get("collection"),
                    "product_type": ai.get("product_type"), "tags": ai.get("tags"), "colors": ai.get("colors"),
                }
                key = hashlib.sha256(f"{batch_id}:{index}".encode()).hexdigest()[:32]
                draft = native_draft(details, key, [generated])
                item.update(status="creating", title=draft["title"])
                _checkpoint(batch_id, lease, items)
                record = await vendor_json("POST", "/products/catalog", token, payload=draft)
                item.update(status="completed", product_id=record["id"])
                item.pop("error", None)
            except HTTPException as error:
                if error.status_code in (401, 403):
                    item.update(status="queued")
                    finish(batch_id, lease, items, payload, "awaiting_sign_in")
                    return
                item.update(status="failed", error=error.detail)
            except Exception as error:
                log.warning("Sendo wholesale batch %s failed (%s).", batch_id, type(error).__name__)
                item.update(status="failed", error="Could not create this product. Retry the batch.")
            _checkpoint(batch_id, lease, items)
        status = "completed_with_errors" if any(item["status"] == "failed" for item in items) else "completed"
        finish(batch_id, lease, items, payload, status)
    finally:
        heartbeat.cancel()
        try:
            await heartbeat
        except asyncio.CancelledError:
            pass
