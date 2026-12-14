"""Same-origin bridge between the vendor portal and Sendo's wholesale API."""

import json
import os
import re
from typing import Annotated, Literal
from urllib.parse import unquote
from uuid import UUID

import requests
from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from app.auth_gate import _secure_cookie, set_session_cookie


router = APIRouter(prefix="/api/wholesale/sendo", tags=["sendo-wholesale"])
MAX_REQUEST_BYTES = 64 * 1024
NO_STORE = {"Cache-Control": "no-store"}
SENDO_VENDOR_COOKIE = "ptos_sendo_vendor"
SESSION_SECONDS = 8 * 60 * 60
_TOKEN = re.compile(r"[A-Za-z0-9._-]{1,512}")


def vendor_bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not _TOKEN.fullmatch(token):
        raise HTTPException(401, "Vendor sign-in required", headers=NO_STORE)
    return token


def seller_id(identity: dict) -> str:
    merchant, vendor = identity.get("merchant_id"), identity.get("vendor_id")
    if type(merchant) is not int or merchant < 1 or type(vendor) is not int or vendor < 1:
        raise HTTPException(502, "Sendo vendor identity is unavailable", headers=NO_STORE)
    return f"sendo-vendor:{merchant}:{vendor}"


def _sendo_request(
    method: str,
    path: str,
    headers: dict[str, str],
    params: list[tuple[str, str]],
    body: bytes | None,
) -> requests.Response:
    origin = (os.getenv("SENDO_WHOLESALE_API_ORIGIN") or os.getenv("SENDO_DELIVERY_URL") or "https://sendo.delivery").strip().rstrip("/")
    with requests.Session() as session:
        # Service requests use only the credentials supplied for this operation.
        session.trust_env = False
        return session.request(
            method,
            f"{origin}/integrations/wholesale{path}",
            headers=headers,
            params=params,
            data=body,
            timeout=(5, 25),
            allow_redirects=False,
        )


async def vendor_json(
    method: str, path: str, token: str, *, params: list[tuple[str, str]] | None = None,
    payload: dict | None = None, search: str | None = None,
) -> dict:
    if not _TOKEN.fullmatch(token):
        raise HTTPException(401, "Vendor sign-in required", headers=NO_STORE)
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    if search is not None:
        headers["X-Wholesale-Search"] = search
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, allow_nan=False).encode()
    try:
        remote = await run_in_threadpool(_sendo_request, method, path, headers, params or [], data)
    except requests.Timeout as error:
        raise HTTPException(504, "Sendo did not respond in time", headers=NO_STORE) from error
    except requests.RequestException as error:
        raise HTTPException(502, "Sendo is temporarily unavailable", headers=NO_STORE) from error

    content_type = remote.headers.get("Content-Type", "").partition(";")[0].strip().lower()
    if remote.status_code >= 500 or 300 <= remote.status_code < 400 or content_type != "application/json":
        raise HTTPException(502, "Sendo is temporarily unavailable", headers=NO_STORE)
    try:
        result = remote.json()
    except ValueError as error:
        raise HTTPException(502, "Sendo returned an unexpected response", headers=NO_STORE) from error
    if not isinstance(result, dict):
        raise HTTPException(502, "Sendo returned an unexpected response", headers=NO_STORE)
    if remote.status_code >= 400:
        detail = result.get("detail")
        if not isinstance(detail, str):
            detail = "Check the submitted fields" if remote.status_code == 422 else "Sendo could not complete this request"
        raise HTTPException(remote.status_code, detail, headers=NO_STORE)
    return result


async def read_vendor_session(token: str) -> tuple[dict, str]:
    identity = await vendor_json("GET", "/session", token)
    seller_id(identity)
    if not all(isinstance(identity.get(key), str) for key in ("merchant_name", "vendor_name")):
        raise HTTPException(502, "Sendo vendor identity is unavailable", headers=NO_STORE)
    return identity, token


async def fetch_vendor_records(
    token: str, resource: str, *, params: list[tuple[str, str]] | None = None,
) -> dict:
    if resource not in ("products", "orders", "customers"):
        raise ValueError("Unsupported vendor resource")
    return await vendor_json("GET", f"/{resource}", token, params=params)


def _session_cookie(result: Response, request: Request, token: str | None = None):
    if not 200 <= result.status_code < 300:
        return result
    try:
        identity = json.loads(result.body)
        seller_id(identity)
        current = token or identity.get("token", "")
        if isinstance(current, str) and _TOKEN.fullmatch(current):
            set_session_cookie(result, request, SENDO_VENDOR_COOKIE, current, SESSION_SECONDS)
    except (HTTPException, ValueError, AttributeError, TypeError):
        # Accept responses from a pre-workspace Sendo deployment during rollout.
        pass
    return result


async def _proxy(request: Request, path: str, *, login: bool = False, listing: bool = False) -> Response:
    headers = {"Accept": "application/json"}
    if not login:
        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 2048:
            raise HTTPException(401, "Vendor sign-in required", headers=NO_STORE)
        headers["Authorization"] = f"Bearer {token}"

    params = []
    if listing:
        params = [(key, request.query_params[key]) for key in ("offset", "limit") if key in request.query_params]
        if path != "/orders":
            search = request.headers.get("X-Wholesale-Search", "")
            if len(search) > 1200 or len(unquote(search)) > 100:
                raise HTTPException(422, "Search is too long", headers=NO_STORE)
            if search:
                headers["X-Wholesale-Search"] = search
            elif "q" in request.query_params:
                params.append(("q", request.query_params["q"]))

    body = None
    if request.method in ("POST", "PUT"):
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(415, "Send a JSON request", headers=NO_STORE)
        payload = bytearray()
        async for chunk in request.stream():
            if len(payload) + len(chunk) > MAX_REQUEST_BYTES:
                raise HTTPException(413, "Request is too large", headers=NO_STORE)
            payload.extend(chunk)
        body = bytes(payload)
        headers["Content-Type"] = "application/json"

    try:
        upstream = await run_in_threadpool(_sendo_request, request.method, path, headers, params, body)
    except requests.Timeout:
        return JSONResponse({"detail": "Sendo did not respond in time"}, status_code=504, headers=NO_STORE)
    except requests.RequestException:
        return JSONResponse({"detail": "Sendo is temporarily unavailable"}, status_code=502, headers=NO_STORE)

    if upstream.status_code >= 500:
        return JSONResponse(
            {"detail": "Sendo is temporarily unavailable"}, status_code=upstream.status_code, headers=NO_STORE
        )
    content_type = upstream.headers.get("Content-Type", "").partition(";")[0].strip().lower()
    if 300 <= upstream.status_code < 400 or content_type != "application/json":
        return JSONResponse({"detail": "Sendo returned an unexpected response"}, status_code=502, headers=NO_STORE)

    if upstream.status_code == 422:
        return JSONResponse({"detail": "Check the submitted fields"}, status_code=422, headers=NO_STORE)

    response_headers = NO_STORE.copy()
    if upstream.status_code == 429 and "Retry-After" in upstream.headers:
        response_headers["Retry-After"] = upstream.headers["Retry-After"]
    return Response(upstream.content, status_code=upstream.status_code, headers=response_headers, media_type="application/json")


@router.post("/session")
async def start_vendor_session(request: Request) -> Response:
    result = await _proxy(request, "/session", login=True)
    return _session_cookie(result, request)


@router.get("/session")
async def vendor_session(request: Request) -> Response:
    result = await _proxy(request, "/session")
    return _session_cookie(result, request, vendor_bearer(request))


@router.post("/session/logout")
async def vendor_logout(request: Request) -> Response:
    token = vendor_bearer(request)
    response = JSONResponse({"ok": True}, headers=NO_STORE)
    if request.cookies.get(SENDO_VENDOR_COOKIE) == token:
        response.delete_cookie(SENDO_VENDOR_COOKIE, path="/", secure=_secure_cookie(request),
                               httponly=True, samesite="lax")
    return response


@router.get("/{resource}")
async def vendor_records(resource: Literal["products", "customers", "orders"], request: Request) -> Response:
    return await _proxy(request, f"/{resource}", listing=True)


@router.post("/{resource}")
async def create_vendor_record(resource: Literal["products", "customers", "orders"], request: Request) -> Response:
    return await _proxy(request, f"/{resource}")


@router.put("/products/{product_id}")
async def edit_vendor_product(product_id: Annotated[int, Path(gt=0)], request: Request) -> Response:
    return await _proxy(request, f"/products/{product_id}")


@router.put("/customers/{customer_id}")
async def edit_vendor_customer(customer_id: UUID, request: Request) -> Response:
    return await _proxy(request, f"/customers/{customer_id}")
