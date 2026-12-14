from datetime import datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.social_agent import delivery, meta, repository as repo, routes, service


@pytest.fixture
def ready():
    store = "handoff_" + uuid4().hex
    repo.save_config(store, {"enabled": True, "live_publish": True})
    run = repo.create_run(store, store, "rolling", 1, {})
    post = repo.create_post(run_id=run["id"], store=store, slot="rolling", position=0,
                            scheduled_for=datetime.utcnow() - timedelta(days=120),
                            product={"id": "42", "title": "Example", "url": "https://example.test/42"}, status="partial")
    return repo.update_post(post["id"], strategy={"caption_ar": "مثال"}, review={"decision": "approve"},
                            platforms={"instagram": {"id": "ig-42"}}, assets=[
                                {"selected": True, "candidate": 1, "shopify": {"url": "https://example.test/image.jpg"}}
                            ])


def test_recovery_handoff_preserves_historical_ig_receipt_and_serializes_actions(ready, monkeypatch):
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    path = "/api/social-agent/posts/" + ready["id"]
    body = {"store": ready["store"], "expected_updated_at": ready["updated_at"], "confirm": True}
    monkeypatch.setattr(routes, "_get_admin", lambda _: None)
    assert client.post(path + "/handoff", json=body).status_code == 401
    monkeypatch.setattr(routes, "_get_admin", lambda _: {"sub": "admin"})
    assert client.post(path + "/handoff", json={**body, "store": "other"}).status_code == 404
    assert client.post(path + "/handoff", json={**body, "confirm": False}).status_code == 400
    queue = client.get("/api/social-agent/recovery", params={"store": ready["store"], "group": "delivery"}).json()["data"]
    assert queue["total"] == 1 and queue["posts"][0]["id"] == ready["id"]
    held = client.post(path + "/handoff", json=body).json()["data"]
    assert held["status"] == "manual_publishing" and "مثال" in held["publish_caption"]
    assert repo.claim_due_posts(ready["store"], datetime.utcnow()) == []
    with pytest.raises(RuntimeError, match="processing"):
        service.publish_post(ready["id"], retry_blocked=True)
    fb = {**body, "platform": "facebook", "permalink": "https://www.facebook.com/our-page/posts/pfbid42?ref=share"}
    assert client.post(path + "/handoff-receipt", json=fb).status_code == 409
    fb["expected_updated_at"] = held["updated_at"]
    assert client.post(path + "/handoff-receipt", json={**fb, "permalink": "https://facebook.com.example.com/p/42"}).status_code == 409
    saved = client.post(path + "/handoff-receipt", json=fb).json()["data"]
    assert saved["status"] == "published" and saved["platforms"]["instagram"] == {"id": "ig-42"}
    assert saved["platforms"]["facebook"]["confirmed_by"] == "admin"
    assert saved["platforms"]["facebook"]["permalink"].endswith("/posts/pfbid42")
    assert repo.recovery_queue(ready["store"], 0, 25)["total"] == 0


def test_handoff_blocks_rejected_or_busy_posts(ready):
    rejected = repo.update_post(ready["id"], review={"decision": "reject"})
    with pytest.raises(RuntimeError, match="approved"):
        delivery.start_handoff(rejected)
    busy = repo.update_post(ready["id"], status="publishing", review={"decision": "approve"})
    with pytest.raises(RuntimeError, match="processing"):
        delivery.start_handoff(busy)
    with repo.db.SessionLocal() as session:
        row = session.get(repo.SocialAgentPost, ready["id"])
        row.updated_at = datetime.utcnow() - timedelta(hours=3)
        session.commit()
    held = delivery.start_handoff(repo.get_post(ready["id"]))
    assert held["platforms"]["facebook"]["verification_required"]
    with pytest.raises(RuntimeError, match="changed"):
        repo.save_delivery_state(busy, status="published", platforms={}, error=None)


def test_ambiguous_publish_cannot_be_retried_before_manual_reconciliation(ready, monkeypatch):
    fb = Mock(side_effect=meta.PublicationUncertain("lost response"))
    ig = Mock(side_effect=AssertionError("Already published"))
    monkeypatch.setattr(meta, "publish_facebook_image", fb)
    monkeypatch.setattr(meta, "publish_instagram_image", ig)
    partial = service.publish_post(ready["id"], retry_blocked=True)
    assert partial["error"]["auto_retry_paused"]
    assert partial["platforms"]["facebook"]["verification_required"]
    partial = service.publish_post(ready["id"], retry_blocked=True)
    assert fb.call_count == 1
    released = delivery.release_handoff(delivery.start_handoff(partial))
    assert released["status"] == "partial" and released["platforms"] == {"instagram": {"id": "ig-42"}}
    fb.side_effect = None
    fb.return_value = {"id": "fb-42"}
    assert service.publish_post(ready["id"], retry_blocked=True)["status"] == "published"
    ig.assert_not_called()


def test_unfinished_preview_returns_to_preview(ready):
    preview = repo.update_post(ready["id"], status="preview_ready", platforms={})
    assert delivery.release_handoff(delivery.start_handoff(preview))["status"] == "preview_ready"


def test_measuring_existing_receipt_during_publish_preserves_new_receipt(ready, monkeypatch):
    def facebook(*args, **kwargs):
        repo.update_post(ready["id"], metrics={"instagram": {"likes": 3}})
        return {"id": "fb-42"}
    monkeypatch.setattr(meta, "publish_facebook_image", facebook)
    result = service.publish_post(ready["id"], retry_blocked=True)
    assert result["status"] == "published"
    assert result["metrics"]["instagram"]["likes"] == 3
