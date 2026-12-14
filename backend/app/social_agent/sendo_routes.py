from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.social_agent import sendo, sendo_schedule
from app.system_health_routes import _get_admin


router = APIRouter(prefix="/sendo", tags=["Sendo social agent"])


def admin(request):
    actor = _get_admin(request)
    if not actor:
        raise HTTPException(401, "System administrator authentication is required.")
    return actor


class Decision(BaseModel):
    expected_updated_at: str = Field(min_length=1)
    confirm: bool = False


class Approval(Decision):
    expected_username: str = Field(min_length=1, max_length=30)


class CaptionEdit(BaseModel):
    expected_updated_at: str = Field(min_length=1)
    caption: str = Field(max_length=4000)


class Automation(BaseModel):
    enabled: bool


class Settings(BaseModel):
    patch: dict = Field(default_factory=dict)


@router.get("/dashboard")
def dashboard(request: Request, response: Response):
    admin(request)
    response.headers["Cache-Control"] = "private, no-store"
    return {"data": sendo.dashboard()}


@router.put("/automation")
def automation(request: Request, body: Automation):
    admin(request)
    sendo_schedule.configure({"enabled": body.enabled})
    return {"data": sendo.automation()}


@router.put("/config")
def configure(request: Request, body: Settings):
    admin(request)
    try:
        return {"data": sendo_schedule.configure(body.patch)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def run(request, action):
    admin(request)
    try:
        return {"data": sendo_schedule.operate(action)}
    except sendo.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/batches")
def batches(request: Request):
    return run(request, "batches")


@router.post("/start-now")
def start_now(request: Request):
    return run(request, "start-now")


@router.post("/prepare-next")
def prepare_next(request: Request):
    return run(request, "prepare-next")


@router.post("/analytics")
def analytics(request: Request):
    admin(request)
    return {"data": sendo_schedule.collect_insights()}


@router.post("/generate")
def generate(request: Request):
    admin(request)
    try:
        return {"data": sendo.generate()}
    except sendo.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc


def jpeg(image):
    if not image:
        raise HTTPException(404, "Image unavailable.")
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "private, no-store",
                                                            "X-Content-Type-Options": "nosniff"})


@router.get("/drafts/{draft_id}/image")
def preview(request: Request, draft_id: str):
    admin(request)
    return jpeg(sendo.image_for(draft_id))


@router.get("/media/{draft_id}/{token}.jpg")
def approved_media(draft_id: str, token: str):
    if not token.isascii():
        raise HTTPException(404, "Image unavailable.")
    return jpeg(sendo.image_for(draft_id, token))


@router.post("/drafts/{draft_id}/reject")
def reject(request: Request, draft_id: str, body: Decision):
    admin(request)
    if not body.confirm:
        raise HTTPException(400, "Confirm rejection of this draft.")
    try:
        return {"data": sendo.reject(draft_id, body.expected_updated_at)}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except sendo.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.put("/drafts/{draft_id}/caption")
def edit_caption(request: Request, draft_id: str, body: CaptionEdit):
    admin(request)
    try:
        return {"data": sendo.revise(draft_id, body.expected_updated_at, body.caption)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except sendo.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/drafts/{draft_id}/approve-publish")
def approve(request: Request, draft_id: str, body: Approval):
    actor = admin(request)
    if not body.confirm:
        raise HTTPException(400, "Explicit approval of this draft and Instagram account is required.")
    try:
        return {"data": sendo.approve(draft_id, body.expected_updated_at, body.expected_username,
                                     str(actor.get("sub") or actor.get("email") or "administrator"))}
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except sendo.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except sendo.AccountUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
