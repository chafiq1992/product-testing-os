from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.marketplace_agent import chattbase_client, repository as repo, service
from app.system_health_routes import _get_admin

router = APIRouter(prefix="/api/marketplace-agent", tags=["marketplace-agent"])


def _require_admin(request: Request) -> dict[str, Any]:
    admin = _get_admin(request)
    if not admin:
        raise HTTPException(status_code=401, detail="System administrator authentication is required")
    return admin


class ConfigBody(BaseModel):
    store: str
    patch: dict[str, Any] = Field(default_factory=dict)


class GenerateListingBody(BaseModel):
    store: str
    product_id: str | None = None
    target_profile_id: str = ""
    city: str = ""
    publish_mode: str | None = None


class BatchBody(BaseModel):
    store: str
    count: int = Field(default=3, ge=1, le=10)
    target_profile_id: str = ""


class EditListingBody(BaseModel):
    store: str
    title: str | None = None
    price_mad: float | None = None
    category: str | None = None
    condition: str | None = None
    location: str | None = None
    description: str | None = None
    target_profile_id: str | None = None
    publish_mode: str | None = None


class QueueListingBody(BaseModel):
    store: str
    target_profile_id: str | None = None
    publish_mode: str | None = None


class StoreBody(BaseModel):
    store: str


class ReplyBody(BaseModel):
    store: str
    text: str = Field(min_length=1, max_length=2000)


@router.get("/dashboard")
async def get_dashboard(request: Request, response: Response, store: str = Query("irrakids")):
    _require_admin(request)
    response.headers["Cache-Control"] = "private, no-store"
    return {"data": await run_in_threadpool(service.dashboard, store)}


@router.get("/config")
def get_config(request: Request, response: Response, store: str = Query("irrakids")):
    _require_admin(request)
    response.headers["Cache-Control"] = "private, no-store"
    return {"data": repo.get_config(store)}


@router.put("/config")
def put_config(request: Request, body: ConfigBody):
    _require_admin(request)
    return {"data": repo.save_config(body.store, body.patch)}


@router.get("/catalog")
async def get_catalog(request: Request, store: str = Query("irrakids"), limit: int = Query(30, ge=1, le=100)):
    _require_admin(request)
    try:
        items = await run_in_threadpool(service.ranked_catalog, store)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"data": {"items": items[:limit], "total": len(items)}}


@router.get("/chattbase-status")
async def get_chattbase_status(request: Request, store: str = Query("irrakids")):
    _require_admin(request)
    cfg = repo.get_config(store, include_secrets=True)
    try:
        data = await run_in_threadpool(chattbase_client.check_connection, cfg)
        return {"data": {"connected": True, **data}}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/listings/generate")
async def generate_listing(request: Request, body: GenerateListingBody):
    _require_admin(request)
    try:
        item = await run_in_threadpool(
            service.draft_listing,
            body.store,
            product_id=body.product_id,
            target_profile_id=body.target_profile_id,
            city=body.city,
            publish_mode=body.publish_mode,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"data": item}


@router.post("/listings/batch")
async def generate_batch(request: Request, body: BatchBody):
    _require_admin(request)
    try:
        items = await run_in_threadpool(
            service.draft_batch,
            body.store,
            count=body.count,
            target_profile_id=body.target_profile_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"data": {"items": items}}


@router.patch("/listings/{listing_id}")
def patch_listing(request: Request, listing_id: str, body: EditListingBody):
    _require_admin(request)
    patch = body.model_dump(exclude={"store"}, exclude_none=True)
    updated = repo.update_listing(body.store, listing_id, patch)
    if not updated:
        raise HTTPException(status_code=404, detail="Listing draft not found")
    return {"data": updated}


@router.post("/listings/{listing_id}/queue")
async def queue_listing(request: Request, listing_id: str, body: QueueListingBody):
    _require_admin(request)
    try:
        item = await run_in_threadpool(
            service.approve_and_queue_listing,
            body.store,
            listing_id,
            target_profile_id=body.target_profile_id,
            publish_mode=body.publish_mode,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"data": item}


@router.post("/listings/{listing_id}/reject")
def reject_listing(request: Request, listing_id: str, body: StoreBody):
    _require_admin(request)
    updated = repo.update_listing(body.store, listing_id, {"status": "rejected"})
    if not updated:
        raise HTTPException(status_code=404, detail="Listing draft not found")
    return {"data": updated}


@router.post("/sync")
async def sync_chattbase(request: Request, body: StoreBody):
    _require_admin(request)
    try:
        data = await run_in_threadpool(service.sync_from_chattbase, body.store)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"data": data}


@router.get("/conversations")
async def get_conversations(request: Request, store: str = Query("irrakids"), limit: int = Query(50, ge=1, le=200)):
    _require_admin(request)
    cfg = repo.get_config(store, include_secrets=True)
    if not cfg.get("chattbase_base_url") or not cfg.get("chattbase_agent_key"):
        return {"data": {"items": [], "connected": False}}
    try:
        items = await run_in_threadpool(chattbase_client.list_conversations, cfg, limit)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"data": {"items": items, "connected": True}}


@router.post("/conversations/{thread_id}/reply")
async def reply_conversation(request: Request, thread_id: str, body: ReplyBody):
    _require_admin(request)
    cfg = repo.get_config(body.store, include_secrets=True)
    try:
        res = await run_in_threadpool(chattbase_client.send_reply, cfg, thread_id, body.text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"data": res}


@router.post("/webhook/{store}")
async def chattbase_webhook(store: str, request: Request):
    raw_body = await request.body()
    if len(raw_body) > 2_000_000:
        raise HTTPException(status_code=413, detail="Webhook payload too large")
    cfg = repo.get_config(store, include_secrets=True)
    secret = str(cfg.get("chattbase_webhook_secret") or "").strip()
    sig = request.headers.get("x-chattbase-signature-256", "")
    if secret and not chattbase_client.verify_webhook_signature(raw_body, sig, secret):
        raise HTTPException(status_code=403, detail="Invalid Chattbase webhook signature")
    try:
        envelope = json.loads(raw_body)
        if not isinstance(envelope, dict):
            raise ValueError("Invalid JSON object")
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Invalid webhook JSON") from exc
    event_type = str(envelope.get("event") or request.headers.get("x-chattbase-event") or "unknown")
    data = envelope.get("data") if isinstance(envelope.get("data"), dict) else {}
    recorded = await run_in_threadpool(service.handle_chattbase_webhook, store, event_type, data)
    return {"ok": True, "event_id": recorded["id"]}
