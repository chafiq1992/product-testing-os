from __future__ import annotations

import hmac
import os
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.social_agent import delivery, meta, repository as repo, service, shopify
from app.social_agent.openai_agents import image_generator_status
from app.social_agent.settings import validate_pipeline
from app.system_health_routes import _get_admin
from app.worker_loops import worker_loops_enabled, worker_loops_state
from app.social_agent import sendo_routes, sendo_connection


router = APIRouter(prefix="/api/social-agent", tags=["social-agent"])
router.include_router(sendo_routes.router)
router.include_router(sendo_connection.router)


def _require_admin(request: Request) -> dict[str, Any]:
    admin = _get_admin(request)
    if not admin:
        raise HTTPException(status_code=401, detail="System administrator authentication is required")
    return admin


def _require_scheduler_or_admin(request: Request) -> None:
    expected = (os.getenv("SOCIAL_AGENT_SCHEDULER_SECRET") or "").strip()
    supplied = (request.headers.get("x-social-agent-key") or "").strip()
    if expected and supplied and hmac.compare_digest(expected, supplied):
        return
    if _get_admin(request):
        return
    raise HTTPException(status_code=401, detail="Scheduler authentication failed")


class ConfigBody(BaseModel):
    store: str
    patch: dict[str, Any] = Field(default_factory=dict)
    confirm_live_publish: bool = False


class BatchBody(BaseModel):
    store: str
    slot: str
    local_date: str | None = None
    prepare_one_now: bool = True


class StoreBody(BaseModel):
    store: str


class PublishBody(BaseModel):
    store: str
    force: bool = False
    confirm: bool = False


class ManualReviewBody(BaseModel):
    store: str
    candidate: int = Field(ge=1, le=3)
    expected_updated_at: str = Field(min_length=1)
    confirm: bool = False
    note: str = Field(default="", max_length=1000)


class HandoffBody(StoreBody):
    expected_updated_at: str = Field(min_length=1)
    confirm: bool = False


class ReceiptBody(HandoffBody):
    platform: Literal["facebook", "instagram"]
    permalink: str = Field(min_length=1, max_length=2048)


def _store_post(post_id: str, store: str) -> dict[str, Any]:
    post = repo.get_post(post_id)
    if not post or repo.canonical_store(post.get("store")) != repo.canonical_store(store):
        raise HTTPException(status_code=404, detail="Post not found for this store")
    return post


@router.get("/recovery")
def get_recovery_queue(request: Request, response: Response, store: str, offset: int = Query(0, ge=0),
                       limit: int = Query(25, ge=1, le=50), group: Literal["delivery", "review"] | None = None):
    _require_admin(request)
    response.headers["Cache-Control"] = "private, no-store"
    return {"data": repo.recovery_queue(store, offset, limit, group)}


@router.get("/instagram-recovery")
def instagram_recovery_status(request: Request, response: Response, store: str):
    _require_admin(request)
    response.headers["Cache-Control"] = "private, no-store"
    return {"data": repo.db.get_app_setting(repo.canonical_store(store), repo.INSTAGRAM_RECOVERY_KEY)}


def _apply_handoff(post_id, body, operation, *args):
    post = _store_post(post_id, body.store)
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation is required.")
    if post["updated_at"] != body.expected_updated_at:
        raise HTTPException(status_code=409, detail="The post changed. Reopen it to see the latest delivery receipts.")
    try:
        result = operation(post, *args)
        return {"data": {**result, "publish_caption": service._caption(result)}}
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/posts/{post_id}/handoff")
def start_handoff(request: Request, post_id: str, body: HandoffBody):
    _require_admin(request)
    return _apply_handoff(post_id, body, delivery.start_handoff)


@router.post("/posts/{post_id}/handoff-receipt")
def confirm_handoff_receipt(request: Request, post_id: str, body: ReceiptBody):
    admin = _require_admin(request)
    actor = str(admin.get("sub") or admin.get("email") or "administrator")
    return _apply_handoff(post_id, body, delivery.record_receipt, body.platform, body.permalink, actor)


@router.post("/posts/{post_id}/handoff-release")
def release_handoff(request: Request, post_id: str, body: HandoffBody):
    _require_admin(request)
    return _apply_handoff(post_id, body, delivery.release_handoff)


@router.get("/posts/{post_id}/review")
async def manual_review(request: Request, response: Response, post_id: str, store: str):
    _require_admin(request)
    response.headers["Cache-Control"] = "private, no-store"
    post = _store_post(post_id, store)
    return {"data": {**post, "publish_caption": service._caption(post)}}


@router.post("/posts/{post_id}/review-draft")
async def manual_review_draft(request: Request, post_id: str, body: StoreBody):
    _require_admin(request)
    _store_post(post_id, body.store)
    try:
        return {"data": await run_in_threadpool(service.regenerate_for_manual_review, post_id)}
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/posts/{post_id}/approve-publish")
async def manual_approve_publish(request: Request, post_id: str, body: ManualReviewBody):
    admin = _require_admin(request)
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Confirm that you reviewed the image and findings before publishing")
    _store_post(post_id, body.store)
    try:
        return {"data": await run_in_threadpool(service.manually_approve_and_publish, post_id,
            body.candidate, body.expected_updated_at, str(admin.get("sub") or admin.get("email") or "administrator"), body.note)}
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.get("/dashboard")
async def get_dashboard(request: Request, store: str):
    _require_admin(request)
    return {"data": await run_in_threadpool(service.dashboard, store)}


@router.get("/catalog-preview")
async def get_catalog_preview(request: Request, store: str, limit: int = 20):
    _require_admin(request)
    try:
        return {"data": await run_in_threadpool(service.catalog_preview, store, limit)}
    except Exception as error:
        return {"error": str(error), "data": {"products": [], "active_count": 0, "eligible_count": 0}}


@router.get("/connection")
async def get_connection(request: Request, store: str):
    _require_admin(request)
    shopify_status = await run_in_threadpool(shopify.upload_capability, store)
    generator_status = image_generator_status(repo.get_config(store))
    try:
        meta_status = await run_in_threadpool(meta.connection, store)
        return {"data": {
            **meta_status, "meta_ready": bool(meta_status.get("ready")),
            "shopify": shopify_status,
            "image_generator": generator_status,
            "ready": bool(meta_status.get("ready") and shopify_status.get("ready") and generator_status.get("ready")),
        }}
    except Exception as error:
        return {"error": str(error), "data": {
            "ready": False, "meta_ready": False, "shopify": shopify_status,
            "image_generator": generator_status,
        }}


@router.put("/config")
async def put_config(request: Request, body: ConfigBody):
    _require_admin(request)
    requested_live = bool(body.patch.get("live_publish"))
    current = repo.get_config(body.store)
    requested_enabled = bool(body.patch.get("enabled", current.get("enabled")))
    candidate_config = {**current, **(body.patch or {})}
    try:
        validate_pipeline(candidate_config)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    generator_status = image_generator_status(candidate_config)
    if requested_enabled and not generator_status.get("ready"):
        raise HTTPException(
            status_code=400,
            detail=f"{generator_status.get('label')} is selected but its API key is not configured",
        )
    if (requested_enabled or requested_live) and not shopify.upload_capability(body.store).get("ready"):
        raise HTTPException(
            status_code=400,
            detail=f"Store '{repo.canonical_store(body.store)}' needs Shopify write_files permission before automation can be enabled",
        )
    if requested_live and not current.get("live_publish") and not body.confirm_live_publish:
        raise HTTPException(status_code=400, detail="confirm_live_publish=true is required to enable live posting")
    if requested_live and not current.get("live_publish"):
        try:
            connection = await run_in_threadpool(meta.connection, body.store)
        except Exception as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if not connection.get("ready"):
            raise HTTPException(status_code=400, detail="The selected store needs its own Facebook Page and Instagram connection")
    config = repo.save_config(body.store, body.patch)
    armed = repo.arm_preview_posts(body.store) if config.get("live_publish") and not current.get("live_publish") else 0
    return {"data": {"config": config, "armed_preview_posts": armed}}


@router.post("/batches")
async def create_batch(request: Request, body: BatchBody):
    _require_admin(request)
    try:
        local_day = date.fromisoformat(body.local_date) if body.local_date else None
        run = await run_in_threadpool(service.queue_batch, body.store, body.slot, local_day)
        prepared = await run_in_threadpool(service.prepare_one, run["id"]) if body.prepare_one_now and run.get("status") != "completed" else None
        return {"data": {"run": repo.get_run(run["id"]), "prepared": prepared}}
    except Exception as error:
        return {"error": str(error)}


@router.post("/start-now")
async def start_now(request: Request, body: StoreBody):
    _require_admin(request)
    try:
        return {"data": await run_in_threadpool(service.start_now, body.store)}
    except Exception as error:
        return {"error": str(error)}


@router.post("/prepare-next")
async def prepare_next(request: Request, body: StoreBody):
    _require_admin(request)
    try:
        return {"data": await run_in_threadpool(service.prepare_next, body.store)}
    except Exception as error:
        return {"error": str(error)}


@router.post("/publish-due")
async def publish_due(request: Request, body: StoreBody):
    _require_admin(request)
    try:
        return {"data": await run_in_threadpool(service.publish_due, body.store, 3)}
    except Exception as error:
        return {"error": str(error)}


@router.post("/posts/{post_id}/publish")
async def publish_one(request: Request, post_id: str, body: PublishBody):
    _require_admin(request)
    if not body.confirm:
        raise HTTPException(status_code=400, detail="confirm=true is required for manual publishing")
    post = repo.get_post(post_id)
    if not post or repo.canonical_store(post.get("store")) != repo.canonical_store(body.store):
        raise HTTPException(status_code=404, detail="Post not found for this store")
    try:
        return {"data": await run_in_threadpool(service.publish_post, post_id, force=body.force, retry_blocked=True)}
    except Exception as error:
        return {"error": str(error)}


@router.post("/analytics")
async def refresh_analytics(request: Request, body: StoreBody):
    _require_admin(request)
    try:
        return {"data": await run_in_threadpool(service.collect_analytics, body.store)}
    except Exception as error:
        return {"error": str(error)}


@router.post("/scheduler/tick")
async def scheduler_tick(request: Request, store: str | None = None):
    _require_scheduler_or_admin(request)
    # This tick queues, prepares and publishes posts to Meta and Instagram, and
    # nothing in the path holds a lease or a lock. A second deployment ticking
    # on the same five-minute schedule publishes everything twice, so it refuses
    # outright where scheduled work is switched off — including for an admin
    # calling it by hand. See app/worker_loops.py.
    if not worker_loops_enabled():
        raise HTTPException(
            status_code=503,
            detail=(
                "Scheduled work is disabled on this deployment "
                f"({worker_loops_state()}); another deployment owns the social-agent scheduler."
            ),
        )
    return {"data": await run_in_threadpool(service.scheduler_tick, store)}
