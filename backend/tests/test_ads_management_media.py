import json
from app.integrations import meta_client


def test_extract_safe_facebook_iframe_url_validates_host_scheme_and_path():
    valid_preview = (
        '<iframe src="https://www.facebook.com/ads/api/preview_iframe.php?d=AQK1&amp;t=ABC2" '
        'width="500" height="400"></iframe>'
    )
    assert (
        meta_client._extract_safe_facebook_iframe_url(valid_preview)
        == "https://www.facebook.com/ads/api/preview_iframe.php?d=AQK1&t=ABC2"
    )

    valid_plugin = (
        "<iframe src='https://www.facebook.com/plugins/video.php?href=https%3A%2F%2Fwww.facebook.com%2Fpage%2Fvideos%2F123'></iframe>"
    )
    assert meta_client._extract_safe_facebook_iframe_url(valid_plugin) == (
        "https://www.facebook.com/plugins/video.php?href=https%3A%2F%2Fwww.facebook.com%2Fpage%2Fvideos%2F123"
    )

    # Reject non-Facebook domains, HTTP, and arbitrary Facebook paths
    assert meta_client._extract_safe_facebook_iframe_url('<iframe src="https://evil.example/ads/api/preview_iframe.php"></iframe>') is None
    assert meta_client._extract_safe_facebook_iframe_url('<iframe src="http://www.facebook.com/ads/api/preview_iframe.php?d=1"></iframe>') is None
    assert meta_client._extract_safe_facebook_iframe_url('<iframe src="https://www.facebook.com/arbitrary/path"></iframe>') is None
    assert meta_client._extract_safe_facebook_iframe_url('<iframe src="javascript:alert(1)"></iframe>') is None


def test_list_campaign_ads_media_resolves_images_videos_carousels_and_filters_deleted(monkeypatch):
    calls = []

    def fake_get(path, params=None):
        params = dict(params or {})
        calls.append((path, params))
        if path == "camp_1/ads":
            return {
                "data": [
                    {
                        "id": "ad_deleted",
                        "name": "Deleted Ad",
                        "adset_id": "adset_1",
                        "account_id": "12345",
                        "effective_status": "DELETED",
                        "creative": {"id": "cr_del"},
                    },
                    {
                        "id": "ad_paused_img",
                        "name": "Paused Image Ad",
                        "adset_id": "adset_1",
                        "account_id": "12345",
                        "effective_status": "PAUSED",
                        "creative": {
                            "id": "cr_img",
                            "object_story_spec": {
                                "page_id": "9001",
                                "link_data": {
                                    "image_hash": "hash_img_1",
                                    "name": "Summer Hoodie",
                                    "message": "Livraison gratuite",
                                    "description": "100% Cotton",
                                    "link": "https://shop.example/hoodie",
                                    "call_to_action": {"type": "SHOP_NOW", "value": {"link": "https://shop.example/hoodie"}},
                                },
                            },
                        },
                    },
                    {
                        "id": "ad_active_vid",
                        "name": "Active Video Hook",
                        "adset_id": "adset_1",
                        "account_id": "12345",
                        "effective_status": "ACTIVE",
                        "preview_shareable_link": "https://fb.me/preview1",
                        "creative": {
                            "id": "cr_vid",
                            "object_story_spec": {
                                "page_id": "9001",
                                "video_data": {
                                    "video_id": "vid_100",
                                    "title": "Watch in action",
                                    "message": "Video primary copy",
                                    "call_to_action": {"type": "ORDER_NOW", "value": {"link": "https://shop.example/v"}},
                                },
                            },
                        },
                    },
                    {
                        "id": "ad_carousel",
                        "name": "Carousel Mix",
                        "adset_id": "adset_2",
                        "account_id": "12345",
                        "effective_status": "ADSET_PAUSED",
                        "creative": {
                            "id": "cr_car",
                            "object_story_spec": {
                                "page_id": "9001",
                                "link_data": {
                                    "message": "Carousel body",
                                    "link": "https://shop.example/c",
                                    "child_attachments": [
                                        {"image_hash": "hash_car_1", "name": "Slide 1", "link": "https://shop.example/c1"},
                                        {"video_id": "vid_200", "name": "Slide 2 Video", "link": "https://shop.example/c2"},
                                    ],
                                },
                            },
                        },
                    },
                ]
            }
        if path == "act_12345/adimages":
            hashes = json.loads(params["hashes"])
            return {
                "data": [
                    {"hash": h, "url": f"https://scontent.fbcdn.net/{h}.jpg"}
                    for h in hashes
                ]
            }
        if path == "vid_100":
            return {
                "id": "vid_100",
                "source": "https://video.fbcdn.net/vid_100.mp4",
                "length": 23.6,
                "picture": "https://scontent.fbcdn.net/vid_100_small.jpg",
                "permalink_url": "/9001/videos/vid_100/",
                "thumbnails": {
                    "data": [
                        {"uri": "https://scontent.fbcdn.net/vid_100_low.jpg", "width": 160, "height": 90, "is_preferred": False},
                        {"uri": "https://scontent.fbcdn.net/vid_100_hd.jpg", "width": 1080, "height": 1920, "is_preferred": True},
                    ]
                },
            }
        if path == "vid_200":
            # First call (user token) omits source; page token retry returns source!
            if meta_client._active_token() == "page-token-9001":
                return {
                    "id": "vid_200",
                    "source": "https://video.fbcdn.net/vid_200_page.mp4",
                    "length": 12.0,
                    "picture": "https://scontent.fbcdn.net/vid_200.jpg",
                }
            return {
                "id": "vid_200",
                "length": 12.0,
                "picture": "https://scontent.fbcdn.net/vid_200.jpg",
                "permalink_url": "/9001/videos/vid_200/",
            }
        if path == "9001" and params.get("fields") == "access_token":
            return {"access_token": "page-token-9001"}
        if path == "cr_vid":
            return {"id": "cr_vid", "thumbnail_url": "https://scontent.fbcdn.net/cr_vid_720.jpg"}
        raise AssertionError(f"unexpected Meta GET: {path} {params}")

    monkeypatch.setattr(meta_client, "ACCESS", "user-token")
    monkeypatch.setattr(meta_client, "_get", fake_get)

    grouped = meta_client.list_campaign_ads_media("camp_1")

    assert set(grouped.keys()) == {"adset_1", "adset_2"}
    # Deleted ad excluded; ACTIVE ad sorted ahead of PAUSED ad
    assert [a["ad_id"] for a in grouped["adset_1"]] == ["ad_active_vid", "ad_paused_img"]

    vid_ad = grouped["adset_1"][0]
    assert vid_ad["media_type"] == "video"
    assert vid_ad["video_id"] == "vid_100"
    assert vid_ad["video_url"] == "https://video.fbcdn.net/vid_100.mp4"
    assert vid_ad["thumbnail_url"] == "https://scontent.fbcdn.net/vid_100_hd.jpg"
    assert vid_ad["video_duration"] == 23.6
    assert vid_ad["permalink_url"] == "https://www.facebook.com/9001/videos/vid_100/"
    assert vid_ad["embed_url"].startswith("https://www.facebook.com/plugins/video.php?href=")
    assert vid_ad["preview_shareable_link"] == "https://fb.me/preview1"

    img_ad = grouped["adset_1"][1]
    assert img_ad["media_type"] == "image"
    assert img_ad["image_url"] == "https://scontent.fbcdn.net/hash_img_1.jpg"
    assert img_ad["headline"] == "Summer Hoodie"
    assert img_ad["primary_text"] == "Livraison gratuite"
    assert img_ad["cta_type"] == "SHOP_NOW"

    car_ad = grouped["adset_2"][0]
    assert car_ad["media_type"] == "carousel"
    assert len(car_ad["carousel_items"]) == 2
    assert car_ad["carousel_items"][0]["media_type"] == "image"
    assert car_ad["carousel_items"][0]["image_url"] == "https://scontent.fbcdn.net/hash_car_1.jpg"
    assert car_ad["carousel_items"][1]["media_type"] == "video"
    assert car_ad["carousel_items"][1]["video_url"] == "https://video.fbcdn.net/vid_200_page.mp4"


def test_list_campaign_ads_media_handles_asset_feed_spec_dynamic_creative(monkeypatch):
    def fake_get(path, params=None):
        params = dict(params or {})
        if path == "camp_dco/ads":
            return {
                "data": [
                    {
                        "id": "ad_dco",
                        "name": "Flexible Creative",
                        "adset_id": "adset_dco",
                        "account_id": "555",
                        "effective_status": "ACTIVE",
                        "creative": {
                            "id": "cr_dco",
                            "asset_feed_spec": {
                                "videos": [{"video_id": "v_1", "thumbnail_url": "https://cdn.example/v1.jpg"}],
                                "images": [{"hash": "h_1"}],
                                "titles": [{"text": "DCO Headline"}],
                                "bodies": [{"text": "DCO Primary Text"}],
                                "link_urls": [{"website_url": "https://shop.example/dco"}],
                                "call_to_action_types": ["LEARN_MORE"],
                            },
                        },
                    }
                ]
            }
        if path == "act_555/adimages":
            return {"data": [{"hash": "h_1", "url": "https://scontent.fbcdn.net/h_1.jpg"}]}
        if path == "v_1":
            return {"id": "v_1", "source": "https://video.fbcdn.net/v_1.mp4", "length": 15.0}
        raise AssertionError(f"unexpected Meta GET: {path} {params}")

    monkeypatch.setattr(meta_client, "ACCESS", "user-token")
    monkeypatch.setattr(meta_client, "_get", fake_get)

    grouped = meta_client.list_campaign_ads_media("camp_dco")
    ad = grouped["adset_dco"][0]

    assert ad["media_type"] == "carousel"
    assert len(ad["carousel_items"]) == 2
    assert ad["carousel_items"][0]["media_type"] == "video"
    assert ad["carousel_items"][0]["video_url"] == "https://video.fbcdn.net/v_1.mp4"
    assert ad["carousel_items"][1]["media_type"] == "image"
    assert ad["carousel_items"][1]["image_url"] == "https://scontent.fbcdn.net/h_1.jpg"
    assert ad["headline"] == "DCO Headline"
    assert ad["primary_text"] == "DCO Primary Text"
    assert ad["cta_type"] == "LEARN_MORE"


def test_get_ad_media_playback_returns_fresh_video_and_preview_iframe_fallback(monkeypatch):
    def fake_get(path, params=None):
        params = dict(params or {})
        if path == "ad_777":
            return {
                "id": "ad_777",
                "preview_shareable_link": "https://fb.me/ad777",
                "creative": {
                    "id": "cr_777",
                    "object_story_spec": {
                        "page_id": "888",
                        "video_data": {"video_id": "vid_777"},
                    },
                },
            }
        if path == "vid_777":
            return {
                "id": "vid_777",
                "picture": "https://scontent.fbcdn.net/vid_777.jpg",
                "length": 30.2,
                "permalink_url": "/888/videos/vid_777/",
            }
        if path == "888":
            raise RuntimeError("no page token permission")
        if path == "ad_777/previews":
            if params.get("ad_format") == "MOBILE_FEED_STANDARD":
                return {"data": []}
            if params.get("ad_format") == "DESKTOP_FEED_STANDARD":
                return {
                    "data": [
                        {
                            "body": '<iframe src="https://www.facebook.com/ads/api/preview_iframe.php?d=TOKEN1&amp;t=SIG2"></iframe>'
                        }
                    ]
                }
        raise AssertionError(f"unexpected Meta GET: {path} {params}")

    monkeypatch.setattr(meta_client, "ACCESS", "user-token")
    monkeypatch.setattr(meta_client, "_get", fake_get)

    playback = meta_client.get_ad_media_playback("ad_777")

    assert playback["ad_id"] == "ad_777"
    assert playback["video_id"] == "vid_777"
    assert playback["video_url"] is None
    assert playback["poster_url"] == "https://scontent.fbcdn.net/vid_777.jpg"
    assert playback["duration"] == 30.2
    assert playback["preview_iframe_url"] == "https://www.facebook.com/ads/api/preview_iframe.php?d=TOKEN1&t=SIG2"
    assert playback["ad_format"] == "DESKTOP_FEED_STANDARD"
    assert playback["preview_shareable_link"] == "https://fb.me/ad777"


def test_list_campaign_ads_media_handles_boosted_post_and_bare_creative(monkeypatch):
    def fake_get(path, params=None):
        params = dict(params or {})
        if path == "camp_edge/ads":
            return {
                "data": [
                    {
                        "id": "ad_boosted",
                        "name": "Boosted Reel Post",
                        "adset_id": "adset_edge",
                        "account_id": "321",
                        "effective_status": "ACTIVE",
                        "creative": {
                            "id": "cr_boosted",
                            "object_type": "VIDEO",
                            "thumbnail_url": "https://scontent.fbcdn.net/tiny_64.jpg",
                            "effective_object_story_id": "7001_9999",
                        },
                    },
                    {
                        "id": "ad_bare",
                        "name": "Bare Creative Ad",
                        "adset_id": "adset_edge",
                        "account_id": "321",
                        "effective_status": "ACTIVE",
                        "creative": {"id": "cr_bare"},
                    },
                ]
            }
        if path == "cr_bare":
            assert params.get("thumbnail_width") == 720
            return {
                "id": "cr_bare",
                "title": "Bare Headline",
                "body": "Bare Copy",
                "image_hash": "hash_bare_1",
            }
        if path == "cr_boosted":
            assert params.get("thumbnail_width") == 720
            return {
                "id": "cr_boosted",
                "object_type": "VIDEO",
                "thumbnail_url": "https://scontent.fbcdn.net/cr_boosted_720.jpg",
                "effective_object_story_id": "7001_9999",
            }
        if path == "7001_9999":
            return {
                "full_picture": "https://scontent.fbcdn.net/post_full.jpg",
                "permalink_url": "https://www.facebook.com/7001/videos/555444/",
                "attachments": {
                    "data": [
                        {
                            "media_type": "video",
                            "target": {"id": "555444"},
                        }
                    ]
                },
            }
        if path == "555444":
            return {
                "id": "555444",
                "source": "https://video.fbcdn.net/555444.mp4",
                "length": 18.4,
            }
        if path == "act_321/adimages":
            return {"data": [{"hash": "hash_bare_1", "url": "https://scontent.fbcdn.net/bare_hd.jpg"}]}
        raise AssertionError(f"unexpected Meta GET: {path} {params}")

    monkeypatch.setattr(meta_client, "ACCESS", "user-token")
    monkeypatch.setattr(meta_client, "_get", fake_get)

    grouped = meta_client.list_campaign_ads_media("camp_edge")
    ads_by_id = {row["ad_id"]: row for row in grouped["adset_edge"]}

    boosted = ads_by_id["ad_boosted"]
    assert boosted["media_type"] == "video"
    assert boosted["video_id"] == "555444"
    assert boosted["video_url"] == "https://video.fbcdn.net/555444.mp4"
    assert boosted["thumbnail_url"] == "https://scontent.fbcdn.net/cr_boosted_720.jpg"
    assert boosted["video_duration"] == 18.4
    assert boosted["page_id"] == "7001"

    bare = ads_by_id["ad_bare"]
    assert bare["media_type"] == "image"
    assert bare["image_url"] == "https://scontent.fbcdn.net/bare_hd.jpg"
    assert bare["headline"] == "Bare Headline"
    assert bare["primary_text"] == "Bare Copy"
