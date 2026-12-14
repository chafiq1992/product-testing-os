from datetime import datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.social_agent import instagram_worker as worker, meta, repository as repo, service


@pytest.fixture
def job(monkeypatch):
    store = "worker_" + uuid4().hex
    now = [datetime(2026, 11, 25, 14)]
    monkeypatch.setattr(repo, "utcnow", lambda: now[0])
    # The optimistic version must change even when the test clock stands still.
    real_save = repo.save_delivery_state
    def save(*args, **kwargs):
        now[0] += timedelta(microseconds=1)
        return real_save(*args, **kwargs)
    monkeypatch.setattr(repo, "save_delivery_state", save)
    repo.save_config(store, {"enabled": True, "live_publish": True, "timezone": "UTC",
                             "post_interval_minutes": 30, "minimum_inventory": 1})
    product = {"id": "gid://shopify/Product/42", "url": "https://shop.test/p", "price": 14,
               "compare_at_price": 16, "currency": "MAD"}
    run = repo.create_run(store, store, "rolling", 2, {})
    def create(pos, status="publish_failed", platforms=None):
        post = repo.create_post(run_id=run["id"], store=store, slot="rolling", position=pos,
                                scheduled_for=now[0] - timedelta(days=2-pos), product=product, status=status)
        return repo.update_post(post["id"], strategy={"caption_ar": "Reviewed caption"},
                                review={"decision": "approve"}, platforms=platforms or {},
                                assets=[{"selected": True, "candidate": 1, "shopify": {"url": "https://shop.test/image"}}])
    post = create(0, platforms={"facebook": {"id": "fb"}})
    product_now = {"id": product["id"], "title": "P", "status": "ACTIVE", "onlineStoreUrl": product["url"],
                   "totalInventory": 3, "variants": {"nodes": [{"price": "14", "compareAtPrice": "16",
                       "availableForSale": True, "inventoryQuantity": 3}]}}
    monkeypatch.setattr(worker.shopify, "_gql_store", Mock(return_value={"product": product_now, "shop": {"currencyCode": "MAD"}}))
    api = {}
    for name, result in [("require_publishing_available", None), ("find_instagram_receipt", None),
                         ("create_instagram_container", "container"), ("get_instagram_container_status", "FINISHED"),
                         ("publish_ready_instagram_container", {"id": "new-ig"})]:
        api[name] = Mock(return_value=result)
        monkeypatch.setattr(meta, name, api[name])
    monkeypatch.setattr(meta, "publish_facebook_image", Mock(side_effect=AssertionError("Facebook is outside scope")))
    return store, now, post, product_now, api, create


def test_background_checks_catalog_and_respects_receipt_and_store_spacing(job):
    store, now, post, _, api, create = job
    create(1, "approved")
    assert worker.tick(store, dry_run=True)["phase"] == "idle"
    assert not repo.db.get_app_setting(store, worker.MARKER)
    assert worker.tick(store)["phase"] == "published"
    saved = repo.get_post(post["id"])
    assert saved["platforms"]["instagram"]["id"] == "new-ig" and saved["platforms"]["facebook"]["id"] == "fb"
    assert worker.tick(store)["phase"] == "retry_wait"
    now[0] += timedelta(minutes=31)
    assert worker.tick(store)["phase"] == "published"
    assert api["publish_ready_instagram_container"].call_count == 2
    assert worker.tick(store)["phase"] == "retry_wait"


@pytest.mark.parametrize("change", ["price", "inventory", "inactive", "review", "preview"])
def test_worker_never_sends_unavailable_mismatched_or_unapproved_creative(job, change):
    store, _, post, product, api, _ = job
    if change == "price":
        product["variants"]["nodes"][0]["price"] = "22"
    elif change == "inventory":
        product["totalInventory"] = 0
    elif change == "inactive":
        product["status"] = "DRAFT"
    elif change == "review":
        repo.update_post(post["id"], review={"decision": "reject"})
    else:
        repo.save_config(store, {"live_publish": False})
    worker.tick(store)
    api["create_instagram_container"].assert_not_called()
    api["publish_ready_instagram_container"].assert_not_called()


def test_worker_recovers_ambiguous_write_without_resubmitting(job):
    store, now, post, _, api, _ = job
    api["publish_ready_instagram_container"].side_effect = meta.PublicationUncertain("Lost response")
    assert worker.tick(store)["phase"] == "verifying"
    saved = repo.get_post(post["id"])
    assert saved["platforms"]["instagram"]["verification_required"]
    api["find_instagram_receipt"].return_value = {"id": "real-ig", "permalink": "https://www.instagram.com/p/post/"}
    now[0] += timedelta(minutes=16)
    assert worker.tick(store)["phase"] == "reconciled"
    assert repo.get_post(post["id"])["platforms"]["instagram"]["id"] == "real-ig"
    api["publish_ready_instagram_container"].assert_called_once()


def test_pending_container_survives_tick_and_regular_publisher(job):
    store, now, post, _, api, _ = job
    api["get_instagram_container_status"].side_effect = ["IN_PROGRESS", "FINISHED"]
    assert worker.tick(store)["phase"] == "waiting_media"
    assert service.publish_post(post["id"], retry_blocked=True)["platforms"]["instagram"]["container_id"] == "container"
    now[0] += timedelta(minutes=6)
    assert worker.tick(store)["phase"] == "published"
    api["create_instagram_container"].assert_called_once()


def test_incomplete_feed_or_manual_reservation_cannot_trigger_new_upload(job):
    store, _, post, _, api, _ = job
    api["find_instagram_receipt"].side_effect = meta.InstagramHistoryUncertain("Incomplete history")
    assert worker.tick(store)["phase"] == "retry_wait"
    api["create_instagram_container"].assert_not_called()
    repo.update_post(post["id"], status="manual_publishing")
    assert worker.tick(store)["phase"] == "idle"


def test_existing_receipt_from_feed_reconciled_without_upload(job):
    store, _, _, _, api, _ = job
    api["find_instagram_receipt"].return_value = {"id": "existing"}
    assert worker.tick(store)["phase"] == "reconciled"
    api["create_instagram_container"].assert_not_called()
    api["publish_ready_instagram_container"].assert_not_called()
