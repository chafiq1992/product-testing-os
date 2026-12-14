from datetime import datetime, timezone
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from app.social_agent import meta


@pytest.fixture
def graph(monkeypatch):
    cfg = {"page_id": "page", "instagram_id": "instagram", "version": "v23.0", "token": "test-token"}
    monkeypatch.setattr(meta, "_page_credentials", lambda store: cfg)
    transport = Mock()
    monkeypatch.setattr(meta, "_timed_meta_request", transport)
    monkeypatch.setattr(meta.time, "sleep", Mock())
    return transport


def response(body, status=200):
    output = Mock(status_code=status)
    output.json.return_value = body
    return output


def instagram():
    return meta.publish_instagram_image("test", image_url="https://cdn.shopify.com/s/files/1/poster.png?v=17&width=1024",
                                        caption="Approved caption", alt_text="Approved alt text")


def test_instagram_publishes_existing_poster_after_processing_and_explicit_not_ready(graph):
    graph.side_effect = [
        response({"id": "container"}),
        response({"status_code": "IN_PROGRESS"}),
        response({"status_code": "FINISHED"}),
        response({"error": {"code": 9007, "message": "Media not ready"}}, 400),
        response({"status_code": "FINISHED"}),
        response({"id": "published"}),
    ]
    assert instagram() == {"id": "published", "container_id": "container"}
    calls = graph.call_args_list
    assert [(call.args[0], call.args[1].split("/")[-1]) for call in calls] == [
        ("POST", "media"), ("GET", "container"), ("GET", "container"),
        ("POST", "media_publish"), ("GET", "container"), ("POST", "media_publish"),
    ]
    asset = urlsplit(calls[0].kwargs["data"]["image_url"])
    assert asset.path == "/s/files/1/poster.png"
    assert parse_qs(asset.query) == {"v": ["17"], "width": ["1024"], "format": ["jpg"]}
    assert calls[0].kwargs["data"]["alt_text"] == "Approved alt text"
    assert calls[3].kwargs["data"]["creation_id"] == calls[5].kwargs["data"]["creation_id"] == "container"


@pytest.mark.parametrize("status", ["ERROR", "EXPIRED", "PUBLISHED", "IN_PROGRESS"])
def test_instagram_does_not_publish_when_container_is_unready(graph, status):
    graph.side_effect = [response({"id": "container"}), *[response({"status_code": status}) for _ in range(3)]]
    error = meta.PublicationUncertain if status == "PUBLISHED" else RuntimeError
    with pytest.raises(error):
        instagram()
    assert all(call.args[0] == "GET" for call in graph.call_args_list[1:])


@pytest.mark.parametrize("failure", [requests.ReadTimeout(), requests.ConnectionError(), response({}, 503), response({})])
def test_missing_publication_receipt_is_ambiguous(graph, failure):
    graph.side_effect = [response({"id": "container"}), response({"status_code": "FINISHED"}), failure]
    with pytest.raises(meta.PublicationUncertain):
        instagram()
    assert graph.call_count == 3
    graph.side_effect = [failure]
    with pytest.raises(meta.PublicationUncertain):
        meta.publish_facebook_image("test", image_url="https://cdn.shopify.com/poster.png", caption="Caption")
    assert graph.call_count == 4


def test_container_creation_timeout_is_retryable_and_redacted(graph):
    graph.side_effect = requests.ReadTimeout("sensitive request URL")
    with pytest.raises(RuntimeError) as caught:
        instagram()
    assert not isinstance(caught.value, meta.PublicationUncertain)
    assert "sensitive" not in str(caught.value)


def test_analytics_queries_only_the_automatic_destination(graph):
    graph.return_value = response({"like_count": 5})
    metrics = meta.collect_post_metrics("test", {
        "facebook": {"id": "https://facebook.com/page/posts/post", "source": "manual"},
        "instagram": {"id": "12345"},
    })
    assert metrics["facebook"] == {}
    assert metrics["instagram"]["likes"] == 5
    assert all("/12345" in call.args[1] for call in graph.call_args_list)


def test_manual_receipts_require_no_meta_credentials(monkeypatch):
    credentials = Mock(side_effect=AssertionError("unexpected Graph request"))
    monkeypatch.setattr(meta, "_page_credentials", credentials)
    metrics = meta.collect_post_metrics("test", {"instagram": {"id": "https://instagram.com/p/post", "source": "manual"}})
    assert metrics["instagram"] == {}
    credentials.assert_not_called()


def test_worker_can_checkpoint_each_phase_and_retry_the_same_container(graph):
    graph.side_effect = [
        response({"id": "saved-container"}), response({"status_code": "FINISHED"}),
        response({"error": {"code": 9007, "message": "Not ready"}}, 400),
        response({"id": "post"}),
    ]
    container = meta.create_instagram_container("store", "https://shop.test/a.jpg", "Caption", "Alt")
    assert container == "saved-container"
    assert graph.call_count == 1
    assert meta.get_instagram_container_status("store", container) == "FINISHED"
    with pytest.raises(RuntimeError) as caught:
        meta.publish_ready_instagram_container("store", container)
    assert caught.value.code == "9007"
    assert not isinstance(caught.value, meta.PublicationUncertain)
    assert graph.call_count == 3
    assert meta.publish_ready_instagram_container("store", container) == {"id": "post", "container_id": container}
    assert graph.call_count == 4


def media(media_id="post", *, caption="Exact caption", timestamp="2025-12-09T15:06:02+0000", kind="IMAGE"):
    return {"id": media_id, "caption": caption, "timestamp": timestamp,
            "permalink": f"https://www.instagram.com/p/{media_id}/", "media_type": kind}


def test_reconcile_recovers_unique_full_caption_in_publication_window_from_next_page(graph):
    graph.side_effect = [
        response({"data": [media("video", kind="VIDEO"), media("older", timestamp="2025-12-09T14:00:00+0000"),
                           media("later", timestamp="2100-12-11T14:00:00+0000"), media("different", caption="Exact caption!")],
                  "paging": {"next": "https://example.invalid/anything?access_token=ignore&after=next-page"}}),
        response({"data": [media()]}),
    ]
    receipt = meta.find_instagram_receipt("store", "Exact caption", datetime(2025, 12, 9, 15, 6, 2, 900000))
    assert receipt == {"id": "post", "permalink": "https://www.instagram.com/p/post/"}
    calls = graph.call_args_list
    assert all(call.args == ("GET", "https://graph.facebook.com/v23.0/instagram/media") for call in calls)
    assert calls[1].kwargs["params"]["after"] == "next-page"
    assert calls[1].kwargs["params"]["access_token"] == "test-token"
    assert all(call.kwargs["timeout"] <= 10 for call in calls)


def test_reconcile_rejects_identical_captions_from_distinct_posts_across_time_based_pages(graph):
    cutoff = int(datetime(2025, 12, 10, tzinfo=timezone.utc).timestamp())
    graph.side_effect = [
        response({"data": [media()], "paging": {"next": f"https://graph.facebook.com/edge?until={cutoff}&__paging_token=more"}}),
        response({"data": [media("second")]}),
    ]
    with pytest.raises(meta.InstagramHistoryUncertain, match="Multiple Instagram"):
        meta.find_instagram_receipt("store", "Exact caption", datetime(2025, 12, 9, 12))
    assert graph.call_count == 2
    assert graph.call_args.kwargs["params"]["__paging_token"] == "more"


def test_incomplete_feed_scan_cannot_claim_unique_receipt(graph):
    graph.side_effect = [
        response({"data": [media()], "paging": {"next": "https://graph.facebook.com/edge", "cursors": {"after": str(n)}}})
        for n in range(10)
    ]
    with pytest.raises(meta.InstagramHistoryUncertain, match="page limit"):
        meta.find_instagram_receipt("store", "Exact caption", datetime(2025, 12, 9, tzinfo=timezone.utc))
    assert graph.call_count == 10


def test_reconciliation_requires_timestamp_for_exact_match(graph):
    graph.return_value = response({"data": [media(), media("indeterminate", timestamp="missing")]})
    with pytest.raises(meta.InstagramHistoryUncertain, match="timestamp"):
        meta.find_instagram_receipt("store", "Exact caption", datetime(2025, 12, 9))


def test_reconcile_only_reports_absence_after_successful_exhaustive_lookup(graph):
    graph.side_effect = [requests.ReadTimeout(), response({"data": [media("older", timestamp="2024-01-01T00:00:00Z")]})]
    with pytest.raises(meta.InstagramHistoryUncertain, match="Cannot read"):
        meta.find_instagram_receipt("store", "Exact caption", datetime(2025, 12, 9))
    assert meta.find_instagram_receipt("store", "Exact caption", datetime(2025, 12, 9)) is None
