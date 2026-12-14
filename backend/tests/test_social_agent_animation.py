"""Animated posters: GPT Image GIF -> frame review -> MP4 -> Instagram Reel, behind animated_every."""
import base64
import json
import shutil
import subprocess
from datetime import datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from PIL import Image

from app.social_agent import delivery, meta
from app.social_agent import openai_agents as agents
from app.social_agent import repository as repo
from app.social_agent import service

URL = "https://irraki.com/products/item"


def _gif(frames: int = 4, size=(64, 80)) -> bytes:
    images = [Image.new("RGB", size, (40 * i % 255, 120, 200)) for i in range(frames)]
    output = BytesIO()
    images[0].save(output, format="GIF", save_all=frames > 1, append_images=images[1:], duration=200, loop=0)
    return output.getvalue()


def _png_data_url() -> str:
    output = BytesIO()
    Image.new("RGB", (16, 20), "white").save(output, format="PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()


def _review(**overrides):
    review = {"decision": "approve", "score": 96, "summary_en": "Good", "score_reasoning_en": "Good",
              "score_breakdown": {"product_fidelity": 98, "realism": 95, "geometry": 96, "text_logo_integrity": 98,
                                  "copy_factuality": 96},
              "source_product_differences": [], "arabic_errors": [], "visual_errors": [], "factual_risks": [],
              "strengths": [], "repair_instruction": "", "observed_image_text": [], "image_text_errors": [],
              "headline_logic_errors": [], "caption_logic_errors": []}
    review.update(overrides)
    return review


@pytest.mark.parametrize("patch", [{"animated_every": 1}, {"animated_every": 11}, {"animated_frame_count": 17},
                                   {"animated_image_model": "gpt-image-2.5-flare"}, {"animated_video_seconds": 2}])
def test_invalid_animation_settings_are_rejected(patch):
    with pytest.raises(ValueError):
        repo.save_config("anim_" + uuid4().hex, patch)


def test_animation_is_off_by_default_and_one_in_n_when_enabled(monkeypatch):
    assert repo.DEFAULT_CONFIG["animated_every"] == 0
    saved = repo.save_config("anim_" + uuid4().hex, {"animated_every": 5, "animated_image_model": "gpt-image-2.6-sunburst"})
    assert saved["animated_every"] == 5
    still = {"assets": [{"selected": True}]}
    moving = {"assets": [{"selected": True, "animation": {"status": "failed"}}]}
    unapproved = {"assets": [{"selected": False}]}
    history = []
    monkeypatch.setattr(service.repo, "list_posts", lambda store, limit=40: history)
    assert not service._animation_due("s", {"animated_every": 0}, "new")
    # Like the offer rotation, a fresh store first publishes N-1 still posts.
    assert not service._animation_due("s", {"animated_every": 3}, "new")
    history[:] = [still, still]
    assert service._animation_due("s", {"animated_every": 3}, "new")
    history[:] = [still, unapproved, moving]
    assert not service._animation_due("s", {"animated_every": 3}, "new")  # only one approved post since
    history[:] = [still, still, moving]
    assert service._animation_due("s", {"animated_every": 3}, "new")


def test_gif_frames_refuse_stills_and_review_frames_end_on_the_last_frame():
    with pytest.raises(RuntimeError):
        agents.gif_frames(_gif(frames=1))
    with pytest.raises(RuntimeError):
        agents.gif_frames(b"not an image")
    frames = agents.animation_review_frames(_gif(frames=5))
    assert len(frames) == 3 and all(frame.startswith("data:image/png;base64,") for frame in frames)
    last = Image.open(BytesIO(base64.b64decode(frames[-1].split(",", 1)[1])))
    assert last.getpixel((0, 0))[0] == pytest.approx(160, abs=8)


def test_generate_animation_requests_gif_frames_with_both_references(monkeypatch):
    sdk = Mock()
    sdk.images.edit.return_value = SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(_gif()).decode())])
    monkeypatch.setattr(agents, "_openai_client", lambda: sdk)
    monkeypatch.setattr(agents, "_download_source", lambda url: (b"source", "image/png"))
    config = {**repo.DEFAULT_CONFIG, "animated_frame_count": 6, "animated_frame_ms": 300}
    gif = agents.generate_animation({"images": [{"url": "https://s/p.png"}]},
                                    {"image_copy": {"headline_ar": "طقم أزرق"}}, _png_data_url(), config)
    assert agents.gif_frames(gif)
    call = sdk.images.edit.call_args.kwargs
    assert call["model"] == "gpt-image-2.6-flare" and call["output_format"] == "gif"
    assert call["extra_body"] == {"frame_count": 6, "frame_duration_ms": 300}
    assert [name for name, _, _ in call["image"]] == ["original-product", "approved-poster"]
    assert "طقم أزرق" in call["prompt"] and "does not move" in call["prompt"]
    sdk.images.edit.return_value = SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(_gif(1)).decode())])
    with pytest.raises(RuntimeError, match="animated GIF"):
        agents.generate_animation({"images": [{"url": "https://s/p.png"}]}, {}, _png_data_url(), config)


def test_animation_review_sees_every_sampled_frame_and_keeps_the_fidelity_gates(monkeypatch):
    calls = []

    def response(**kwargs):
        calls.append(kwargs)
        return _review(score_breakdown={**_review()["score_breakdown"], "product_fidelity": 90})

    monkeypatch.setattr(agents, "_response_json", response)
    product = {"url": URL, "images": [{"url": "https://s/p.png"}]}
    strategy = {"caption_ar": f"طقم.\n{URL}", "offer_type": "none", "image_copy": {"headline_ar": "h"}}
    result = agents.review_animation(product, strategy, _gif(frames=5), repo.DEFAULT_CONFIG, 1)
    assert result["decision"] == "reject" and result["reviewed_frames"] == 3
    images = calls[0]["images"]
    assert images[0] == "https://s/p.png" and len(images) == 4
    assert "animation for an Instagram Reel" in calls[0]["system"]
    order = json.loads(calls[0]["user"].split("\n", 1)[1])["image_order"]
    assert order[1].endswith("(last animation frame)") and len(order) == 4


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="ffmpeg is not installed")
def test_gif_becomes_a_reels_ready_mp4(tmp_path):
    video = agents.animation_to_mp4(_gif(frames=4, size=(65, 81)), seconds=4)
    path = tmp_path / "out.mp4"
    path.write_bytes(video)
    probe = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        check=True, capture_output=True).stdout)
    streams = {s["codec_type"]: s for s in probe["streams"]}
    assert streams["video"]["codec_name"] == "h264" and streams["video"]["pix_fmt"] == "yuv420p"
    assert streams["video"]["r_frame_rate"] == "30/1"
    assert streams["video"]["width"] % 2 == 0 and streams["video"]["height"] % 2 == 0
    assert streams["audio"]["codec_name"] == "aac" and streams["audio"]["sample_rate"] == "48000"
    assert 3.9 <= float(probe["format"]["duration"]) <= 4.2
    # Instagram needs the moov atom before the media data.
    assert video.find(b"moov") < video.find(b"mdat")


def _prepared_post(monkeypatch, animation_review):
    store = "anim_" + uuid4().hex
    repo.save_config(store, {"enabled": True, "live_publish": True, "animated_every": 2})
    product = {"id": "p1", "title": "Set", "url": URL, "price": 100, "images": [{"url": "https://s/p.png"}]}
    run = repo.create_run(store, store + ":t", "rolling", 1, {
        "local_date": "2026-11-30", "products": [product], "scheduled_for": ["2026-11-30T12:00:00Z"],
    })
    # One earlier still post, so with animated_every=2 this one is animated.
    old_run = repo.create_run(store, store + ":old", "rolling", 1, {"local_date": "2026-11-29", "products": [product]})
    earlier = repo.create_post(run_id=old_run["id"], store=store, slot="rolling", position=0,
                               scheduled_for=datetime.utcnow() - timedelta(hours=2), product=product, status="published")
    repo.update_post(earlier["id"], assets=[{"candidate": 1, "selected": True}])
    monkeypatch.setattr(service, "create_strategy", lambda *a, **k: {
        "theme": "product_spotlight", "visual_directions": ["d"], "caption_ar": f"طقم.\n{URL}",
        "alt_text_ar": "طقم", "image_copy": {"headline_ar": "h"}})
    monkeypatch.setattr(service, "generate_candidate", Mock(return_value=_png_data_url()))
    monkeypatch.setattr(service, "review_candidate", Mock(return_value=_review()))
    monkeypatch.setattr(service, "generate_animation", Mock(return_value=_gif()))
    monkeypatch.setattr(service, "review_animation", Mock(return_value=animation_review))
    monkeypatch.setattr(service, "animation_to_mp4", Mock(return_value=b"mp4"))
    upload = Mock(side_effect=lambda store, **kw: {"url": "https://cdn.shopify.com/v.mp4" if kw.get("content_type") == "VIDEO"
                                                   else "https://cdn.shopify.com/p.png"})
    monkeypatch.setattr(service.shopify, "upload_file_bytes", upload)
    post = service.prepare_one(run["id"])["post"]
    return post, upload


def test_approved_animation_is_published_on_instagram_as_a_reel_and_facebook_keeps_the_still(monkeypatch):
    post, upload = _prepared_post(monkeypatch, _review())
    animation = next(a for a in post["assets"] if a["selected"])["animation"]
    assert animation["status"] == "approved" and animation["video"]["url"] == "https://cdn.shopify.com/v.mp4"
    video_upload = next(c.kwargs for c in upload.call_args_list if c.kwargs.get("content_type") == "VIDEO")
    assert video_upload["mime_type"] == "video/mp4" and video_upload["filename"].endswith("-animated.mp4")
    assert delivery.approved_animation(post) == "https://cdn.shopify.com/v.mp4"
    fb, ig = Mock(return_value={"id": "fb"}), Mock(return_value={"id": "ig"})
    monkeypatch.setattr(meta, "publish_facebook_image", fb)
    monkeypatch.setattr(meta, "publish_instagram_image", ig)
    repo.update_post(post["id"], scheduled_for=datetime.utcnow() - timedelta(minutes=1))
    service.publish_post(post["id"], force=True)
    assert fb.call_args.kwargs["image_url"] == "https://cdn.shopify.com/p.png"
    assert ig.call_args.kwargs["video_url"] == "https://cdn.shopify.com/v.mp4"
    assert ig.call_args.kwargs["image_url"] == "https://cdn.shopify.com/p.png"


def test_rejected_or_failed_animation_keeps_the_still_post(monkeypatch):
    post, upload = _prepared_post(monkeypatch, _review(decision="reject", visual_errors=["Product moved"]))
    assert post["status"] == "approved"
    assert next(a for a in post["assets"] if a["selected"])["animation"]["status"] == "rejected"
    assert all(c.kwargs.get("content_type") != "VIDEO" for c in upload.call_args_list)
    assert delivery.approved_animation(post) is None
    monkeypatch.setattr(service, "generate_animation", Mock(side_effect=RuntimeError("GIF preview access required")))
    failed = service._animate("s", {}, {}, {"data_url": "x", "candidate": 1}, repo.DEFAULT_CONFIG, "post-id")
    assert failed["status"] == "failed" and "GIF preview" in failed["error"]["message"]


def test_reel_container_uses_the_video_and_the_still_as_cover(monkeypatch):
    cfg = {"page_id": "page", "instagram_id": "instagram", "version": "v23.0", "token": "t"}
    monkeypatch.setattr(meta, "_page_credentials", lambda store: cfg)
    calls = []
    monkeypatch.setattr(meta, "_call", lambda method, cfg, path, payload=None, **kw: calls.append((path, payload)) or {"id": "c1"})
    meta.create_instagram_container("s", "https://cdn.shopify.com/s/files/poster.png?v=1", "Caption", "Alt",
                                    video_url="https://cdn.shopify.com/v.mp4")
    path, payload = calls[0]
    assert path == "instagram/media"
    assert payload["media_type"] == "REELS" and payload["video_url"] == "https://cdn.shopify.com/v.mp4"
    assert payload["share_to_feed"] == "true" and "format=jpg" in payload["cover_url"]
    assert "image_url" not in payload
    meta.create_instagram_container("s", "https://cdn.shopify.com/s/files/poster.png?v=1", "Caption", "Alt")
    assert "media_type" not in calls[1][1] and "format=jpg" in calls[1][1]["image_url"]
