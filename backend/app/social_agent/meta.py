from __future__ import annotations

import os
import hashlib
import re
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from app.integrations.meta_client import _timed_meta_request
from app.social_agent import repository as repo

_permission_cache: dict[str, tuple[float, dict[str, Any]]] = {}


class PublicationUncertain(RuntimeError):
    """Meta may have published the post without returning a usable receipt."""


class InstagramHistoryUncertain(RuntimeError):
    """Instagram history could not establish one receipt or a confirmed absence."""


class _MetaAPIError(RuntimeError):
    def __init__(self, code: Any, message: str):
        super().__init__(f"Meta API error {code}: {message}")
        self.code = str(code)


def publishing_permissions(store: str | None) -> dict[str, Any]:
    """Read granted scopes; a readable Page is not proof of publishing access."""
    fingerprint = _credential_fingerprint(store)
    cached = _permission_cache.get(fingerprint)
    if cached and time.monotonic() - cached[0] < 60:
        return cached[1]
    result: dict[str, Any] = {"verified": False, "missing": {}}
    try:
        response = _call("GET", _credentials(store), "me/permissions")
        if isinstance(response.get("data"), list):
            granted = {item.get("permission") for item in response["data"] if item.get("status") == "granted"}
            result = {"verified": True, "missing": {
                "facebook": [scope for scope in ("pages_manage_posts", "pages_read_engagement") if scope not in granted],
                "instagram": [scope for scope in ("instagram_basic", "instagram_content_publish") if scope not in granted],
            }}
    except Exception:
        # Some Page tokens cannot enumerate permissions. Preserve 'unknown'.
        pass
    if len(_permission_cache) > 100:
        _permission_cache.clear()
    _permission_cache[fingerprint] = (time.monotonic(), result)
    return result


def is_permission_error(error: Any) -> bool:
    message = str(error).lower()
    return any(value in message for value in ("pages_manage_posts", "pages_read_engagement", "instagram_content_publish",
        "meta api error 190:", "meta api error 200:", "meta api error 10:", "publishing permission blocked"))


def _credential_fingerprint(store: str | None) -> str:
    try:
        cfg = _credentials(store)
        value = cfg["token"] + cfg["page_id"] + cfg.get("instagram_id", "")
    except RuntimeError:
        value = "unconfigured"
    return hashlib.sha256(value.encode()).hexdigest()


def publishing_blocks(store: str | None) -> dict[str, Any]:
    value = repo.db.get_app_setting(repo.canonical_store(store), "social_agent_publishing_blocks") or {}
    return value.get("platforms", {}) if value.get("credential_fingerprint") == _credential_fingerprint(store) else {}


def record_publishing_error(store: str | None, platform: str, error: Any) -> None:
    if not is_permission_error(error):
        return
    blocks = publishing_blocks(store)
    if platform in blocks:
        return
    blocks[platform] = {"reason": str(error)[:1200], "action": (
        "Grant pages_manage_posts and pages_read_engagement to this app, ensure the connected account can create Page content, "
        "and replace the configured Page token. App Review / Advanced Access may be required. Then retry the failed platform."
        if platform == "facebook" else "Restore the Instagram publishing permission and connected account access, then retry the failed platform.")}
    repo.db.set_app_setting(repo.canonical_store(store), "social_agent_publishing_blocks",
        {"credential_fingerprint": _credential_fingerprint(store), "platforms": blocks})


def clear_publishing_block(store: str | None, platform: str) -> None:
    blocks = publishing_blocks(store)
    if platform in blocks:
        blocks.pop(platform)
        repo.db.set_app_setting(repo.canonical_store(store), "social_agent_publishing_blocks",
            {"credential_fingerprint": _credential_fingerprint(store), "platforms": blocks})


def require_publishing_available(store: str | None, platform: str) -> None:
    block = publishing_blocks(store).get(platform)
    if block:
        raise RuntimeError("Publishing permission blocked: " + block["action"])
    missing = publishing_permissions(store).get("missing", {}).get(platform) or []
    if missing:
        raise RuntimeError("Publishing permission blocked: connected Meta token is missing " + ", ".join(missing)
                           + ". Regenerate the token with these permissions, then retry the failed platform.")


def _suffix(store: str | None) -> str:
    value = re.sub(r"[^A-Za-z0-9]", "_", (store or "").strip().upper())
    return f"_{value}" if value else ""


def _credentials(store: str | None) -> dict[str, str]:
    label = (store or "").strip().lower()
    if label == "sendo":
        from app.social_agent.sendo_connection import credentials
        return credentials()
    if label == "nouralibas":
        label = "irrakids"
    suffix = _suffix(label)
    # The historical unsuffixed credentials belong to Irrakids. Never inherit
    # them for another Shopify store: doing so could publish the right product
    # to the wrong Facebook Page and Instagram account.
    allow_legacy = label in {"", "default", "irrakids"}
    page_token = os.getenv(f"META_PAGE_ACCESS_TOKEN{suffix}", "")
    token = page_token or os.getenv(f"META_ACCESS_TOKEN{suffix}", "")
    page_id = os.getenv(f"META_PAGE_ID{suffix}", "")
    instagram_id = os.getenv(f"META_INSTAGRAM_ACCOUNT_ID{suffix}", "")
    if allow_legacy:
        page_token = page_token or os.getenv("META_PAGE_ACCESS_TOKEN", "")
        token = page_token or token or os.getenv("META_ACCESS_TOKEN", "")
        page_id = page_id or os.getenv("META_PAGE_ID", "")
        instagram_id = instagram_id or os.getenv("META_INSTAGRAM_ACCOUNT_ID", "")
    version = os.getenv("META_API_VERSION", "v23.0")
    if not token:
        raise RuntimeError(f"Meta publishing credentials are not configured for store '{label or 'default'}'")
    if not page_id:
        raise RuntimeError(f"META_PAGE_ID{suffix} is not configured")
    return {
        "token": token, "page_id": page_id, "instagram_id": instagram_id,
        "version": version, "explicit_page_token": "1" if page_token else "0", "store": label or "default",
    }


def _call(method: str, cfg: dict[str, str], path: str, payload: dict[str, Any] | None = None, *,
          publishing: bool = False, timeout: float = 120) -> dict[str, Any]:
    data = dict(payload or {})
    data["access_token"] = cfg["token"]
    url = f"https://graph.facebook.com/{cfg['version']}/{path.lstrip('/')}"
    try:
        response = _timed_meta_request(method.upper(), url, data=data if method.upper() == "POST" else None,
                                       params=data if method.upper() == "GET" else None, timeout=timeout)
    except requests.ConnectTimeout:
        raise RuntimeError("Connection to Meta timed out before the request could be sent") from None
    except requests.RequestException as error:
        # Request exception strings can contain GET query parameters including the token.
        if publishing:
            raise PublicationUncertain("Meta's publication response was lost. Check the destination for the post.") from None
        raise RuntimeError(f"Meta request failed ({type(error).__name__})") from None
    if publishing and response.status_code >= 500:
        raise PublicationUncertain(f"Meta returned HTTP {response.status_code} during publication. Check the destination for the post.")
    try:
        body = response.json()
    except Exception:
        body = {"raw": response.text[:1000]}
    if response.status_code >= 400 or (isinstance(body, dict) and body.get("error")):
        error = body.get("error") if isinstance(body, dict) else None
        message = error.get("message") if isinstance(error, dict) else str(body)
        code = error.get("code") if isinstance(error, dict) else response.status_code
        raise _MetaAPIError(code, message)
    return body if isinstance(body, dict) else {}


def _page_credentials(store: str | None) -> dict[str, str]:
    """Resolve a Page access token without persisting or exposing it.

    Meta's Page and Instagram publishing endpoints expect the Page credential
    returned by ``/me/accounts`` when the configured secret is a user token.
    System-user and already-configured Page tokens continue to work as-is.
    """
    cfg = _credentials(store)
    if cfg.get("explicit_page_token") == "1":
        return cfg
    try:
        accounts = _call("GET", cfg, "me/accounts", {
            "fields": "id,access_token,instagram_business_account{id}", "limit": 100,
        })
        for account in accounts.get("data") or []:
            if str(account.get("id") or "") != cfg["page_id"]:
                continue
            access_token = str(account.get("access_token") or "")
            if access_token:
                cfg["token"] = access_token
            instagram = account.get("instagram_business_account") or {}
            if not cfg.get("instagram_id") and instagram.get("id"):
                cfg["instagram_id"] = str(instagram["id"])
            break
    except Exception:
        # A Page/system-user token might not have a meaningful /me/accounts
        # edge. The direct token remains the correct fallback in that case.
        pass
    return cfg


def connection(store: str | None) -> dict[str, Any]:
    cfg = _page_credentials(store)
    page = _call("GET", cfg, cfg["page_id"], {"fields": "id,name,instagram_business_account{id,username,name,profile_picture_url}"})
    instagram = page.get("instagram_business_account") or {}
    if not cfg.get("instagram_id") and instagram.get("id"):
        cfg["instagram_id"] = str(instagram["id"])
    return {
        "page": {"id": page.get("id"), "name": page.get("name")},
        "instagram": instagram,
        "ready": bool(page.get("id") and cfg.get("instagram_id")),
        "store": cfg.get("store"),
        "publishing_blocks": publishing_blocks(store),
        "publishing_permissions": publishing_permissions(store),
    }


def _instagram_id(cfg: dict[str, str]) -> str:
    if cfg.get("instagram_id"):
        return cfg["instagram_id"]
    page = _call("GET", cfg, cfg["page_id"], {"fields": "instagram_business_account{id}"})
    value = ((page.get("instagram_business_account") or {}).get("id"))
    if not value:
        raise RuntimeError("The configured Facebook Page has no connected Instagram professional account")
    return str(value)


def publish_facebook_image(store: str | None, *, image_url: str, caption: str) -> dict[str, Any]:
    cfg = _page_credentials(store)
    facebook = _call("POST", cfg, f"{cfg['page_id']}/photos", {
        "url": image_url, "caption": caption, "published": "true",
    }, publishing=True)
    receipt = facebook.get("post_id") or facebook.get("id")
    if not receipt:
        raise PublicationUncertain("Facebook did not return a publication ID. Check the Page for the photo.")
    return {"id": receipt, "photo_id": facebook.get("id")}


def _instagram_image_url(url: str) -> str:
    # Existing approved posters are PNG files on Shopify Files. Request a JPEG
    # rendition of the same asset, including its original version and sizing.
    parts = urlsplit(url)
    if not (parts.hostname == "cdn.shopify.com" or parts.path.startswith("/cdn/shop/")):
        return url
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "format"]
    query.append(("format", "jpg"))
    return urlunsplit(parts._replace(query=urlencode(query)))


def create_instagram_container(store: str | None, image_url: str, caption: str, alt_text: str,
                               video_url: str | None = None) -> str:
    cfg = _page_credentials(store)
    payload: dict[str, Any] = {
        "image_url": _instagram_image_url(image_url), "caption": caption, "alt_text": alt_text[:1000],
    }
    if video_url:
        # Instagram feed posts accept JPEG only; an animated poster goes out as a Reel
        # shared to the feed, with the approved still as its cover.
        payload = {"media_type": "REELS", "video_url": video_url, "cover_url": _instagram_image_url(image_url),
                   "caption": caption, "share_to_feed": "true"}
    container = _call("POST", cfg, f"{_instagram_id(cfg)}/media", payload)
    creation_id = str(container.get("id") or "")
    if not creation_id:
        raise RuntimeError("Instagram did not create a media container")
    return creation_id


def get_instagram_container_status(store: str | None, container_id: str) -> str:
    state = _call("GET", _page_credentials(store), container_id, {"fields": "status_code"})
    status = str(state.get("status_code") or "").upper()
    if status not in {"FINISHED", "IN_PROGRESS", "ERROR", "EXPIRED", "PUBLISHED"}:
        raise RuntimeError("Instagram returned an unknown media container status")
    return status


def publish_ready_instagram_container(store: str | None, container_id: str) -> dict[str, Any]:
    cfg = _page_credentials(store)
    published = _call("POST", cfg, f"{_instagram_id(cfg)}/media_publish", {"creation_id": container_id}, publishing=True)
    if not published.get("id"):
        raise PublicationUncertain(f"Instagram did not return a publication ID for container {container_id}.")
    return {"id": published["id"], "container_id": container_id}


def publish_instagram_image(store: str | None, *, image_url: str, caption: str, alt_text: str,
                            video_url: str | None = None) -> dict[str, Any]:
    creation_id = create_instagram_container(store, image_url, caption, alt_text, video_url=video_url)
    for attempt in range(3):
        if attempt:
            time.sleep(60)
        status = get_instagram_container_status(store, creation_id)
        if status == "FINISHED":
            try:
                return publish_ready_instagram_container(store, creation_id)
            except _MetaAPIError as error:
                # Meta can reject a container as not ready even after FINISHED.
                # Only that explicit rejection is safe to submit again.
                if error.code == "9007" and attempt < 2:
                    continue
                raise
        if status == "PUBLISHED":
            raise PublicationUncertain("Instagram reports that the image is already published. Check the account for its permalink.")
        if status != "IN_PROGRESS":
            raise RuntimeError(f"Instagram image processing failed: {status}")
    raise RuntimeError("Instagram is still processing the image. Publication was not submitted.")


def find_instagram_receipt(store: str | None, caption: str, since: datetime,
                           media_types: tuple[str, ...] = ("IMAGE",)) -> dict[str, Any] | None:
    """Find an exact image (or Reel) caption since the first attempt, or confirm its absence."""
    if not caption:
        raise InstagramHistoryUncertain("A saved caption is required to reconcile the post.")
    # The database uses naive UTC and Graph reports whole-second timestamps.
    start = (since if since.tzinfo else since.replace(tzinfo=timezone.utc)).replace(microsecond=0)
    end = datetime.now(timezone.utc)
    if start > end:
        raise InstagramHistoryUncertain("The saved publication time is in the future.")
    try:
        cfg = _page_credentials(store)
        path = f"{_instagram_id(cfg)}/media"
    except RuntimeError as error:
        raise InstagramHistoryUncertain(f"Cannot read this account's Instagram history: {error}") from error
    params: dict[str, Any] = {"fields": "id,caption,timestamp,permalink,media_type", "limit": 100,
                              "since": int(start.timestamp()) - 1, "until": int(end.timestamp()) + 1}
    matches: dict[str, dict[str, Any]] = {}
    deadline = time.monotonic() + 30
    for _ in range(10):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise InstagramHistoryUncertain("The Instagram history lookup timed out before reaching the first attempt.")
        try:
            page = _call("GET", cfg, path, params, timeout=min(10, remaining))
        except RuntimeError as error:
            raise InstagramHistoryUncertain(f"Cannot read this account's Instagram history: {error}") from error
        if not isinstance(page.get("data"), list):
            raise InstagramHistoryUncertain("Instagram returned an incomplete media list.")
        for item in page["data"]:
            if not isinstance(item, dict):
                raise InstagramHistoryUncertain("Instagram returned an invalid media record.")
            if item.get("caption") != caption:
                continue
            if not item.get("media_type") or not item.get("id"):
                raise InstagramHistoryUncertain("An Instagram caption matched a media record without a type or ID.")
            if item["media_type"] not in media_types:
                continue
            try:
                timestamp = datetime.fromisoformat(item["timestamp"])
                if timestamp.tzinfo is None:
                    raise ValueError("timezone missing")
            except (KeyError, TypeError, ValueError):
                raise InstagramHistoryUncertain("An Instagram caption matched a media record without a valid timestamp.") from None
            if start <= timestamp <= end:
                media_id = str(item["id"])
                matches[media_id] = {"id": media_id, "permalink": item.get("permalink")}
                if len(matches) > 1:
                    raise InstagramHistoryUncertain("Multiple Instagram images match this caption and publication window.")
        paging = page.get("paging", {})
        if not isinstance(paging, dict):
            raise InstagramHistoryUncertain("Instagram returned incomplete paging information.")
        if not paging.get("next"):
            return next(iter(matches.values()), None)
        # Rebuild the continuation against the configured account's endpoint.
        # Graph may return a cursor or a time-based paging token in its URL.
        try:
            continuation = dict(parse_qsl(urlsplit(paging["next"]).query))
        except (TypeError, ValueError, AttributeError):
            raise InstagramHistoryUncertain("Instagram returned an invalid history continuation URL.") from None
        cursors = paging.get("cursors") or {}
        if not isinstance(cursors, dict):
            raise InstagramHistoryUncertain("Instagram returned invalid history cursors.")
        after = cursors.get("after")
        after = after or continuation.get("after")
        if after and after != params.get("after"):
            params["after"] = after
            continue
        until = continuation.get("until", "")
        if not until.isdigit() or not params["since"] <= int(until) <= params["until"]:
            raise InstagramHistoryUncertain("Instagram did not provide a usable history continuation.")
        token = continuation.get("__paging_token", "")
        if int(until) == params["until"] and token == params.get("__paging_token", ""):
            raise InstagramHistoryUncertain("Instagram returned the same history continuation twice.")
        params.pop("after", None)
        params["until"] = int(until)
        if token:
            params["__paging_token"] = token
        else:
            params.pop("__paging_token", None)
    # An incomplete scan cannot establish uniqueness.
    raise InstagramHistoryUncertain("The Instagram history page limit was reached before covering the publication window.")


def publish_image(store: str | None, *, image_url: str, caption: str, alt_text: str) -> dict[str, Any]:
    facebook = publish_facebook_image(store, image_url=image_url, caption=caption)
    instagram = publish_instagram_image(store, image_url=image_url, caption=caption, alt_text=alt_text)
    return {
        "facebook": facebook,
        "instagram": instagram,
    }


def publish_video(store: str | None, *, video_url: str, caption: str) -> dict[str, Any]:
    cfg = _page_credentials(store)
    facebook = _call("POST", cfg, f"{cfg['page_id']}/videos", {"file_url": video_url, "description": caption})
    ig_id = _instagram_id(cfg)
    container = _call("POST", cfg, f"{ig_id}/media", {
        "media_type": "REELS", "video_url": video_url, "caption": caption, "share_to_feed": "true",
    })
    creation_id = str(container.get("id") or "")
    deadline = time.time() + 300
    while time.time() < deadline:
        state = _call("GET", cfg, creation_id, {"fields": "status_code,status"})
        status = str(state.get("status_code") or "").upper()
        if status == "FINISHED":
            break
        if status in {"ERROR", "EXPIRED"}:
            raise RuntimeError(f"Instagram reel processing failed: {state.get('status') or status}")
        time.sleep(5)
    else:
        raise RuntimeError("Instagram reel processing timed out")
    instagram = _call("POST", cfg, f"{ig_id}/media_publish", {"creation_id": creation_id})
    return {
        "facebook": {"id": facebook.get("id")},
        "instagram": {"id": instagram.get("id"), "container_id": creation_id},
    }


def _summary_count(value: Any) -> int:
    try:
        return int((((value or {}).get("summary") or {}).get("total_count")) or 0)
    except Exception:
        return 0


def collect_post_metrics(store: str | None, platforms: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"facebook": {}, "instagram": {}}
    graph_ids = {platform: receipt["id"] for platform, receipt in platforms.items()
                 if platform in result and receipt and receipt.get("id") and receipt.get("source") != "manual"}
    cfg = _page_credentials(store) if graph_ids else {}
    fb_id = graph_ids.get("facebook")
    if fb_id:
        base = _call("GET", cfg, fb_id, {"fields": "created_time,permalink_url,shares,comments.limit(0).summary(true),likes.limit(0).summary(true),reactions.limit(0).summary(true)"})
        fb = {
            "likes": _summary_count(base.get("likes")), "comments": _summary_count(base.get("comments")),
            "reactions": _summary_count(base.get("reactions")), "shares": int((base.get("shares") or {}).get("count") or 0),
            "permalink": base.get("permalink_url"),
        }
        for metric in ("post_impressions_unique", "post_engaged_users", "post_clicks"):
            try:
                insight = _call("GET", cfg, f"{fb_id}/insights", {"metric": metric, "period": "lifetime"})
                rows = insight.get("data") or []
                values = (rows[0].get("values") if rows else []) or []
                fb[metric] = int((values[-1].get("value") if values else 0) or 0)
            except Exception:
                continue
        fb["reach"] = int(fb.get("post_impressions_unique") or 0)
        fb["interactions"] = fb["reactions"] + fb["comments"] + fb["shares"]
        result["facebook"] = fb
    ig_id = graph_ids.get("instagram")
    if ig_id:
        base = _call("GET", cfg, ig_id, {"fields": "timestamp,permalink,like_count,comments_count,media_type,media_product_type"})
        ig = {
            "likes": int(base.get("like_count") or 0), "comments": int(base.get("comments_count") or 0),
            "permalink": base.get("permalink"), "media_type": base.get("media_type"),
        }
        for metric in ("reach", "saved", "shares", "total_interactions", "views"):
            try:
                insight = _call("GET", cfg, f"{ig_id}/insights", {"metric": metric})
                rows = insight.get("data") or []
                value = (rows[0].get("values") or [{}])[-1].get("value") if rows else 0
                ig[metric] = int(value or 0)
            except Exception:
                continue
        ig["interactions"] = int(ig.get("total_interactions") or (ig["likes"] + ig["comments"] + int(ig.get("saved") or 0) + int(ig.get("shares") or 0)))
        result["instagram"] = ig
    reach = int((result["facebook"] or {}).get("reach") or 0) + int((result["instagram"] or {}).get("reach") or 0)
    interactions = int((result["facebook"] or {}).get("interactions") or 0) + int((result["instagram"] or {}).get("interactions") or 0)
    clicks = int((result["facebook"] or {}).get("post_clicks") or 0)
    result["totals"] = {
        "reach": reach, "interactions": interactions, "clicks": clicks,
        "engagement_rate": round(interactions / reach * 100, 2) if reach else 0,
        "click_rate": round(clicks / reach * 100, 2) if reach else 0,
    }
    return result
