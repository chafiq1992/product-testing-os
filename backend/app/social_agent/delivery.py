"""Operator-assisted delivery of a reviewed creative through Meta Business Suite."""

import re
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urlsplit

from app.social_agent import repository as repo


def approved_image(post: dict) -> str:
    review = post.get("review") or {}
    manual = review.get("manual_approval") or {}
    if review.get("decision") != "approve" and not manual:
        raise RuntimeError("The reviewer has not approved this post")
    selected = next((a for a in post.get("assets") or [] if a.get("selected")), {})
    if manual and manual.get("candidate") != selected.get("candidate"):
        raise RuntimeError("The selected image does not match the manual approval")
    image_url = (selected.get("shopify") or {}).get("url")
    if not image_url:
        raise RuntimeError("Approved post has no Shopify-hosted image")
    return image_url


def approved_animation(post: dict) -> str | None:
    """The reviewed MP4 of the selected poster, published on Instagram as a Reel; None means the still image."""
    selected = next((a for a in post.get("assets") or [] if a.get("selected")), {})
    animation = selected.get("animation") or {}
    if animation.get("status") != "approved" or (animation.get("review") or {}).get("decision") != "approve":
        return None
    return (animation.get("video") or {}).get("url") or None


def start_handoff(post: dict) -> dict:
    state = post["status"]
    interrupted = state == "publishing" and (
        datetime.fromisoformat(post["updated_at"].removesuffix("Z")) < repo.utcnow() - repo.PUBLISH_TIMEOUT
    )
    if state not in repo.HANDOFF_STATUSES and not interrupted:
        raise RuntimeError("This post is already processing or still needs review.")
    approved_image(post)
    platforms = dict(post.get("platforms") or {})
    if all((platforms.get(p) or {}).get("id") for p in ("facebook", "instagram")):
        return repo.save_delivery_state(post, status="published", platforms=platforms, error=None)
    if interrupted:
        for platform in ("facebook", "instagram"):
            if not (platforms.get(platform) or {}).get("id"):
                platforms[platform] = {"verification_required": True}
    error = {**(post.get("error") or {}), "handoff_from": state}
    return repo.save_delivery_state(post, status="manual_publishing", platforms=platforms, error=error)


def _permalink(platform: str, value: str) -> str:
    try:
        url = urlsplit(value.strip())
        host = (url.hostname or "").lower()
        if url.scheme != "https" or url.netloc.lower() != host:
            raise ValueError()
        path = url.path.rstrip("/")
        if platform == "instagram" and host in {"instagram.com", "www.instagram.com"}:
            if re.fullmatch(r"/(?:p|reel)/[A-Za-z0-9_-]+", path):
                return "https://www.instagram.com" + path + "/"
        if platform == "facebook" and host in {"facebook.com", "www.facebook.com", "m.facebook.com"}:
            query = parse_qs(url.query)
            keys = {"permalink.php": ("story_fbid", "id"), "story.php": ("story_fbid", "id"),
                    "photo": ("fbid",), "photo.php": ("fbid",)}.get(path.lstrip("/"))
            if keys and all(len(query.get(k, [])) == 1 and re.fullmatch(r"[A-Za-z0-9]+", query[k][0]) for k in keys):
                return "https://www.facebook.com" + path + "?" + urlencode({k: query[k][0] for k in keys})
            if re.fullmatch(r"/(?:[A-Za-z0-9._-]+/posts|reel)/[A-Za-z0-9_-]+", path):
                return "https://www.facebook.com" + path
    except ValueError:
        pass
    raise RuntimeError("Enter the HTTPS link to the published post on the selected platform.")


def record_receipt(post: dict, platform: str, permalink: str, admin: str) -> dict:
    if post["status"] != "manual_publishing":
        raise RuntimeError("Open the Business Suite handoff before recording a receipt.")
    platforms = dict(post.get("platforms") or {})
    if (platforms.get(platform) or {}).get("id"):
        raise RuntimeError("This destination already has a publication receipt.")
    link = _permalink(platform, permalink)
    platforms[platform] = {"id": link, "permalink": link, "source": "manual",
                           "confirmed_by": admin, "confirmed_at": repo.utcnow().isoformat() + "Z"}
    complete = all((platforms.get(p) or {}).get("id") for p in ("facebook", "instagram"))
    error = dict(post.get("error") or {})
    if "platform_errors" in error:
        error["platform_errors"] = {k: v for k, v in error["platform_errors"].items() if k != platform}
    return repo.save_delivery_state(post, status="published" if complete else "manual_publishing",
                                    platforms=platforms, error=None if complete else error)


def release_handoff(post: dict) -> dict:
    if post["status"] != "manual_publishing":
        raise RuntimeError("This post has no active Business Suite handoff.")
    platforms = {p: r for p, r in (post.get("platforms") or {}).items() if r.get("id")}
    origin = (post.get("error") or {}).get("handoff_from")
    status = "partial" if platforms else ("preview_ready" if origin == "preview_ready" else "approved")
    return repo.save_delivery_state(post, status=status, platforms=platforms, error=None)
