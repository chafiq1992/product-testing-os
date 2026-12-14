from __future__ import annotations

import hashlib
import hmac
from typing import Any
from uuid import uuid4

import requests


class ChattbaseClientError(RuntimeError):
    pass


def verify_webhook_signature(body: bytes, signature: str, secret: str) -> bool:
    if not secret:
        return True
    if not signature or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


def _request(cfg: dict[str, Any], method: str, path: str, *, json_body: dict[str, Any] | None = None, timeout: int = 20) -> dict[str, Any]:
    base = str(cfg.get("chattbase_base_url") or "").strip().rstrip("/")
    api_key = str(cfg.get("chattbase_agent_key") or "").strip()
    if not base or not api_key:
        raise ChattbaseClientError("Configure Chattbase Base URL and Agent API Key in Marketplace Agent settings first.")
    url = f"{base}{path}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if cfg.get("chattbase_workspace"):
        headers["X-Workspace"] = str(cfg["chattbase_workspace"]).strip()
    try:
        resp = requests.request(method, url, headers=headers, json=json_body, timeout=timeout)
    except requests.RequestException as exc:
        raise ChattbaseClientError(f"Could not reach Chattbase ({exc})") from exc
    try:
        data = resp.json()
    except Exception:
        data = {}
    if resp.status_code >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        msg = detail if isinstance(detail, str) else f"Chattbase returned HTTP {resp.status_code}"
        raise ChattbaseClientError(msg)
    return data if isinstance(data, dict) else {}


def check_connection(cfg: dict[str, Any]) -> dict[str, Any]:
    return _request(cfg, "GET", "/marketplace/agent/status")


def list_profiles(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    return list(_request(cfg, "GET", "/marketplace/agent/profiles").get("items") or [])


def push_listing(cfg: dict[str, Any], listing: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "external_ref": listing["id"],
        "asset_id": listing.get("target_profile_id") or cfg.get("default_profile_id") or "",
        "source_app": "product_testing_os",
        "shopify_product_id": listing.get("shopify_product_id") or "",
        "shopify_handle": listing.get("shopify_handle") or "",
        "title": listing["title"],
        "price_mad": listing["price_mad"],
        "category": listing.get("category") or "Clothing & Shoes",
        "condition": listing.get("condition") or "New",
        "location": listing.get("location") or cfg.get("default_city") or "Casablanca",
        "description": listing.get("description") or "",
        "images": listing.get("images") or [],
        "tags": listing.get("tags") or [],
        "publish_mode": listing.get("publish_mode") or cfg.get("publish_mode") or "assisted",
    }
    res = _request(cfg, "POST", "/marketplace/agent/listings", json_body=payload)
    return res.get("item") or {}


def list_remote_listings(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    return list(_request(cfg, "GET", "/marketplace/agent/listings?limit=200").get("items") or [])


def list_conversations(cfg: dict[str, Any], limit: int = 50) -> list[dict[str, Any]]:
    return list(_request(cfg, "GET", f"/marketplace/agent/conversations?limit={int(limit)}").get("items") or [])


def send_reply(cfg: dict[str, Any], thread_id: str, text: str, request_id: str | None = None) -> dict[str, Any]:
    return _request(
        cfg,
        "POST",
        f"/marketplace/agent/threads/{thread_id}/reply",
        json_body={"text": text, "request_id": request_id or str(uuid4())},
    )
