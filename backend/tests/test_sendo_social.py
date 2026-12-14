from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db
from app.social_agent import meta, sendo, sendo_creative, sendo_schedule


@pytest.fixture
def agent(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "sendo.db"))
    for table in (db.AppSetting.__table__, sendo.SendoDraft.__table__, sendo_schedule.SendoBatch.__table__):
        table.create(engine)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=engine))
    write = Mock(side_effect=lambda topic, recent, config: {"headline": "عنوان", "caption": "نص التاجر",
        "alt_text": "صورة", "image_prompt": "Merchant illustration", "image_bytes": b"\xff\xd8sample",
        "editorial_angle": "Practical tip"})
    monkeypatch.setattr(sendo_creative, "generate", write)
    graph = Mock(side_effect=AssertionError("A draft tried to contact the publisher"))
    monkeypatch.setattr(meta, "_call", graph)
    yield write, graph
    engine.dispose()


def publisher(monkeypatch):
    from app.social_agent import sendo_connection
    account = {"ready": True, "id": "ig-sendo", "page_id": "page-sendo", "username": "sendolivraison"}
    monkeypatch.setattr(sendo_connection, "account_status", lambda: account)
    monkeypatch.setattr(meta, "_page_credentials", lambda store: {"page_id": "page-sendo", "instagram_id": "ig-sendo"}
                        if store == "sendo" else pytest.fail("wrong store"))
    return account


def test_same_slot_is_idempotent_and_rotates_all_topics(agent):
    write, graph = agent
    first = sendo.generate(slot_key="first-slot")
    assert first["status"] == "awaiting_approval" and first["approved_at"] is None
    assert sendo.generate(slot_key="first-slot")["id"] == first["id"]
    topics = [first["topic_key"]] + [sendo.generate()["topic_key"] for _ in sendo_creative.TOPICS[1:]]
    assert topics == [t["key"] for t in sendo_creative.TOPICS]
    assert sendo.generate()["topic_key"] == topics[0]
    assert sendo.deliver_next() is None
    assert sendo.image_for(first["id"], "guess") is None
    graph.assert_not_called()


def test_only_reviewed_version_can_publish_and_only_to_sendo(agent, monkeypatch):
    _, graph = agent
    publisher(monkeypatch)
    draft = sendo.generate()
    with pytest.raises(sendo.Conflict):
        sendo.approve(draft["id"], "old version", "sendolivraison", "operator")
    with pytest.raises(sendo.AccountUnavailable):
        sendo.approve(draft["id"], draft["updated_at"], "irrakids", "operator")
    graph.assert_not_called()
    graph.side_effect = [{"id": "container"}, {"status_code": "FINISHED"}, {"id": "posted"}]
    result = sendo.approve(draft["id"], draft["updated_at"], "sendolivraison", "operator")
    assert result["media_id"] == "posted" and result["approved_by"] == "operator"
    assert graph.call_args_list[-1].args[2] == "ig-sendo/media_publish"
    assert sendo.deliver_next() is None
    assert sendo.deliver(draft["id"])["status"] == "published"
    assert graph.call_count == 3


def test_caption_edit_keeps_the_image_and_requires_a_fresh_review(agent, monkeypatch):
    publisher(monkeypatch)
    draft = sendo.generate()
    with pytest.raises(ValueError):
        sendo.revise(draft["id"], draft["updated_at"], "   ")
    with pytest.raises(ValueError):
        sendo.revise(draft["id"], draft["updated_at"], "x" * (sendo.CAPTION_LIMIT + 1))
    edited = sendo.revise(draft["id"], draft["updated_at"], "  نص جديد للعلامة  ")
    assert edited["caption"] == "نص جديد للعلامة" and edited["headline"] == draft["headline"]
    assert edited["status"] == "awaiting_approval" and edited["has_image"]
    assert sendo.image_for(draft["id"]) == b"\xff\xd8sample"
    with pytest.raises(sendo.Conflict):
        sendo.revise(draft["id"], draft["updated_at"], "stale edit")
    with pytest.raises(sendo.Conflict):
        sendo.approve(draft["id"], draft["updated_at"], "sendolivraison", "operator")
    with pytest.raises(LookupError):
        sendo.revise("missing", draft["updated_at"], "text")
    rejected = sendo.reject(edited["id"], edited["updated_at"])
    with pytest.raises(sendo.Conflict):
        sendo.revise(rejected["id"], rejected["updated_at"], "too late")


def test_retrying_a_slot_whose_topic_was_retired_uses_a_current_topic(agent):
    write, _ = agent
    write.side_effect = RuntimeError("provider down")
    failed = sendo.generate(slot_key="old-slot")
    assert failed["status"] == "generation_failed"
    with db.SessionLocal() as session:
        session.query(sendo.SendoDraft).filter_by(id=failed["id"]).update(
            {"topic_key": "destination_rate", "topic_title": "Checking a destination rate"})
        session.commit()
    write.side_effect = None
    write.return_value = {"headline": "عنوان", "caption": "نص", "alt_text": "صورة", "image_prompt": "p",
                          "image_bytes": b"\xff\xd8sample", "editorial_angle": "Brand promise"}
    retried = sendo.generate(slot_key="old-slot")
    assert retried["id"] == failed["id"] and retried["status"] == "awaiting_approval"
    assert retried["topic_key"] in {t["key"] for t in sendo_creative.TOPICS}


def test_rejected_draft_never_delivers(agent, monkeypatch):
    publisher(monkeypatch)
    draft = sendo.generate()
    rejected = sendo.reject(draft["id"], draft["updated_at"])
    with pytest.raises(sendo.Conflict):
        sendo.approve(draft["id"], rejected["updated_at"], "sendolivraison", "user")
    assert not sendo.deliver_next()
    agent[1].assert_not_called()


def test_auto_publish_releases_only_complete_overdue_drafts_to_sendo(agent, monkeypatch):
    _, graph = agent
    account = publisher(monkeypatch)
    overdue = sendo.generate()
    rejected = sendo.generate()
    incomplete = sendo.generate()
    sendo.reject(rejected["id"], rejected["updated_at"])
    created_at = datetime(2026, 11, 25, 12)
    due = created_at + timedelta(hours=24)
    with db.SessionLocal() as session:
        drafts = session.query(sendo.SendoDraft)
        drafts.filter_by(id=overdue["id"]).update({"created_at": created_at})
        drafts.filter_by(id=rejected["id"]).update({"created_at": created_at - timedelta(hours=1)})
        drafts.filter_by(id=incomplete["id"]).update({"created_at": created_at - timedelta(hours=2), "caption": ""})
        session.commit()

    assert sendo.deliver_next(now=due) is None
    sendo_schedule.configure({"auto_publish_after_24h": True})
    assert sendo.deliver_next(now=due - timedelta(microseconds=1)) is None
    account["username"] = "different-account"
    assert sendo.deliver_next(now=due) is None
    graph.assert_not_called()

    account["username"] = "sendolivraison"
    graph.side_effect = [{"id": "container"}, {"status_code": "FINISHED"}, {"id": "posted"}]
    result = sendo.deliver_next(now=due)
    assert result["id"] == overdue["id"] and result["media_id"] == "posted"
    assert result["auto_released"] is True
    assert graph.call_args_list[-1].args[2] == "ig-sendo/media_publish"
    assert sendo.deliver_next(now=due) is None
    assert graph.call_count == 3


def test_pausing_sendo_holds_unsent_automatic_deliveries_until_resumed(agent, monkeypatch):
    _, graph = agent
    publisher(monkeypatch)
    sendo_schedule.configure({"auto_publish_after_24h": True})
    draft = sendo.generate()
    now = datetime.utcnow()
    with db.SessionLocal() as session:
        session.query(sendo.SendoDraft).filter_by(id=draft["id"]).update({"created_at": now - timedelta(days=1)})
        session.commit()
    graph.side_effect = [{"id": "container"}, {"status_code": "IN_PROGRESS"}]
    assert sendo.deliver_next(now=now)["status"] == "approved"
    with db.SessionLocal() as session:
        session.query(sendo.SendoDraft).filter_by(id=draft["id"]).update({"retry_at": now})
        session.commit()

    sendo_schedule.configure({"enabled": False})
    assert sendo.deliver_next() is None
    assert graph.call_count == 2
    sendo_schedule.configure({"enabled": True})
    graph.side_effect = [{"status_code": "FINISHED"}, {"id": "posted"}]
    assert sendo.deliver_next()["media_id"] == "posted"
    assert graph.call_count == 4


def test_approved_inflight_polls_and_ambiguous_receipt_never_resubmits(agent, monkeypatch):
    _, graph = agent
    account = publisher(monkeypatch)
    draft = sendo.generate()
    graph.side_effect = [{"id": "container"}, {"status_code": "IN_PROGRESS"}]
    accepted = sendo.approve(draft["id"], draft["updated_at"], "sendolivraison", "operator")
    assert accepted["status"] == "approved"

    def due():
        with db.SessionLocal() as s:
            row = s.query(sendo.SendoDraft).filter_by(id=draft["id"]).one()
            row.retry_at = datetime.utcnow() - timedelta(minutes=1)
            s.commit()

    due()
    account["id"] = "other-account"
    assert sendo.deliver_next()["status"] == "publish_failed"
    assert graph.call_count == 2
    account["id"] = "ig-sendo"
    due()
    graph.side_effect = [{"status_code": "FINISHED"}, meta.PublicationUncertain("Timeout")]
    assert sendo.deliver_next()["status"] == "verifying"
    due()
    monkeypatch.setattr(meta, "find_instagram_receipt", lambda *args: {"id": "existing"})
    graph.side_effect = [{"id": "existing", "username": "sendolivraison", "caption": draft["caption"],
                          "permalink": "https://www.instagram.com/p/example/"}]
    assert sendo.deliver_next()["media_id"] == "existing"
    assert len([c for c in graph.call_args_list if c.args[2].endswith("/media_publish")]) == 1


def test_failed_generation_is_retryable_without_duplicate_posts(agent):
    write, graph = agent
    normal = write.side_effect
    write.side_effect = ValueError("Invalid image response.")
    failed = sendo.generate(slot_key="first-slot")
    assert failed["status"] == "generation_failed"
    write.side_effect = normal
    saved = sendo.generate(slot_key="first-slot")
    assert failed["id"] == saved["id"] and saved["status"] == "awaiting_approval"
    graph.assert_not_called()


def local_clock(hour, minute=0):
    from zoneinfo import ZoneInfo
    return datetime(2026, 11, 25, hour, minute, tzinfo=ZoneInfo("Africa/Casablanca"))


def test_full_rolling_day_uses_six_batches_and_holds_all_27_for_human_review(agent, monkeypatch):
    start = local_clock(9, 55)
    publisher(monkeypatch)
    for i in range(170):
        sendo_schedule.operate("tick", now=start + timedelta(minutes=5 * i))
    dash = sendo.dashboard()
    assert dash["scheduler"]["daily_post_count"] == 27
    assert sorted(r["target_count"] for r in dash["runs"]) == [2, 5, 5, 5, 5, 5]
    assert dash["stats"]["awaiting_approval"] == agent[0].call_count == 27
    assert all(d["approved_at"] is None and d["scheduled_for"] for d in dash["drafts"])
    assert sendo.deliver_next() is None
    agent[1].assert_not_called()


def test_resume_skips_expired_slots_and_turning_off_requires_no_review_changes(agent):
    first = sendo_schedule.operate("tick", now=local_clock(10))
    assert first["post"]["status"] == "awaiting_approval"
    sendo_schedule.configure({"enabled": False})
    assert not sendo_schedule.operate("tick", now=local_clock(11, 55))["post"]
    with pytest.raises(sendo.Conflict):
        sendo_schedule.operate("start-now", now=local_clock(11, 55))
    sendo_schedule.configure({"enabled": True})
    resumed = sendo_schedule.operate("tick", now=local_clock(12))
    assert [s["status"] for s in resumed["run"]["slots"]] == ["awaiting_approval", "skipped", "awaiting_approval", "queued", "queued"]
    assert agent[0].call_count == 2
    agent[1].assert_not_called()


def test_start_now_is_idempotent_and_preserves_new_days_schedule(agent):
    now = local_clock(8)
    first = sendo_schedule.operate("start-now", now=now)
    assert first["post"]["status"] == "awaiting_approval"
    assert first["run"]["slots"][0]["scheduled_for"] == "2026-11-25T07:00:00Z"
    assert sendo_schedule.operate("start-now", now=now + timedelta(minutes=1))["already_started"]
    assert agent[0].call_count == 1
    second = sendo_schedule.operate("prepare-next", now=now)
    assert first["run"]["id"] == second["run"]["id"] and second["run"]["completed_count"] == 2
    tomorrow = sendo_schedule.operate("tick", now=local_clock(10) + timedelta(days=1))
    assert tomorrow["run"]["slots"][0]["scheduled_for"] == "2026-11-26T10:00:00Z"


def test_midnight_activation_only_creates_remaining_slot_and_keeps_policy_locked(agent, monkeypatch):
    actual = sendo_schedule.operate("tick", now=local_clock(0))
    assert actual["run"]["context"]["local_date"] == "2026-11-24"
    assert [s["status"] for s in actual["run"]["slots"]] == ["skipped", "awaiting_approval"]
    for key in ("live_publish", "ai_review_enabled"):
        with pytest.raises(ValueError):
            sendo_schedule.configure({key: True})
    cfg = sendo_schedule.configure({"posting_window_start": "15:30", "batch_size": 2})
    assert cfg["batch_size"] == 2 and cfg["posting_window_start"] == "15:30"
    from app.social_agent import repository, service
    monkeypatch.setattr(repository, "get_post", lambda _: {"store": "sendo"})
    with pytest.raises(RuntimeError, match="human review"):
        service.publish_post("any", force=True)
    agent[1].assert_not_called()


def test_private_queue_and_approved_only_media_route(agent, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.social_agent import sendo_routes
    app = FastAPI()
    app.include_router(sendo_routes.router)
    client = TestClient(app)
    monkeypatch.setattr(sendo_routes, "_get_admin", lambda _: None)
    assert client.post("/sendo/generate").status_code == 401
    draft = sendo.generate()
    base = "/sendo/drafts/" + draft["id"]
    assert client.get(base + "/image").status_code == 401
    assert client.get("/sendo/media/" + draft["id"] + "/guess.jpg").status_code == 404
    monkeypatch.setattr(sendo_routes, "_get_admin", lambda _: {"sub": "reviewer"})
    publisher(monkeypatch)
    assert client.get(base + "/image").headers["cache-control"] == "private, no-store"
    payload = {"expected_updated_at": draft["updated_at"], "expected_username": "sendolivraison"}
    assert client.post(base + "/approve-publish", json=payload).status_code == 400
    agent[1].side_effect = [{"id": "container"}, {"status_code": "IN_PROGRESS"}]
    assert client.post(base + "/approve-publish", json={**payload, "confirm": True}).json()["data"]["status"] == "approved"
    submitted_url = agent[1].call_args_list[0].args[3]["image_url"]
    assert client.get("/sendo/media/" + submitted_url.split("/sendo/media/")[1]).content == b"\xff\xd8sample"
