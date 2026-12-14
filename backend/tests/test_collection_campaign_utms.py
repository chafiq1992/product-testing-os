import asyncio
from urllib.parse import parse_qs, urlparse

import pytest

from app.ads_attribution import campaign_landing_url, collection_product_breakdown, collection_source_report, order_source_fields
from app.integrations import shopify_client


class Response:
    def __init__(self, orders, next_page=None):
        self.orders = orders
        self.headers = {"Link": f'<https://shop.example/orders.json?page_info={next_page}>; rel="next"'} if next_page else {}

    def json(self):
        return {"orders": self.orders}


def test_collection_breakdown_counts_orders_not_units_and_includes_zero_products():
    rows = [tracked_order(i, utm_campaign="111", pt_collection_id="77") for i in ["1", "2", "1", "3"]]
    source = collection_source_report(rows, "111", "77", [], {}, set())
    result = collection_product_breakdown([101, 202, 303, 101], source["orders"], {
        "1": ["101", "101", "202", "999"], "2": ["202"], "3": ["999"],
    })
    assert result["product_ids"] == ["101", "202", "303"]
    assert source["campaign_count"] == source["collection_count"] == 3
    assert {pid: product["count"] for pid, product in result["products"].items()} == {"101": 1, "202": 2, "303": 0}
    assert [order["order_id"] for order in result["products"]["202"]["orders"]] == ["1", "2"]


def test_order_products_are_scoped_paginated_and_deduplicated(monkeypatch):
    pages = [
        Response([{"id": 1, "line_items": [{"product_id": 101, "quantity": 5}, {"product_id": 101}, {"product_id": 202}]}], "next"),
        Response([{"id": 2, "cancelled_at": "2026-08-30", "line_items": [{"product_id": 101}]}]),
    ]
    calls = []

    def fetch(store, path):
        calls.append((store, parse_qs(urlparse(path).query)))
        return pages.pop(0)

    monkeypatch.setattr(shopify_client, "_rest_get_store_raw", fetch)
    result = shopify_client.get_order_product_ids(["1", "2", "1"], store="irranova")
    assert result == {"1": ["101", "202"], "2": []}
    assert calls[0] == ("irranova", {"ids": ["1,2"], "status": ["any"], "limit": ["250"], "fields": ["id,line_items,cancelled_at"]})
    assert calls[1] == ("irranova", {"page_info": ["next"], "limit": ["250"]})


def test_order_products_batch_only_the_attributed_order_ids(monkeypatch):
    calls = []

    def fetch(store, path):
        ids = parse_qs(urlparse(path).query)["ids"][0].split(",")
        calls.append(ids)
        return Response([{"id": oid, "line_items": []} for oid in ids])

    monkeypatch.setattr(shopify_client, "_rest_get_store_raw", fetch)
    ids = [str(i) for i in range(1, 202)]
    assert len(shopify_client.get_order_product_ids(ids)) == 201
    assert list(map(len, calls)) == [100, 100, 1]


@pytest.mark.parametrize("orders", [[], [{"id": 1}]])
def test_missing_order_products_do_not_become_zero_sales(monkeypatch, orders):
    monkeypatch.setattr(shopify_client, "_rest_get_store_raw", lambda *_: Response(orders))
    with pytest.raises(RuntimeError, match="unavailable"):
        shopify_client.get_order_product_ids(["1"])


def test_empty_order_products_skips_shopify(monkeypatch):
    def fail(*_):
        pytest.fail("No Shopify call expected")

    monkeypatch.setattr(shopify_client, "_rest_get_store_raw", fail)
    assert shopify_client.get_order_product_ids([]) == {}


@pytest.fixture
def api(monkeypatch):
    from app import main

    async def no_cache(_key, _ttl, compute):
        return await compute()

    monkeypatch.setattr(main, "_cached", no_cache)
    monkeypatch.setattr(main.db, "get_app_setting", lambda *_: None)
    monkeypatch.setattr(main.db, "set_app_setting", lambda *_: None)
    monkeypatch.setattr(main.db, "collection_mapping_periods", lambda *_: [])
    monkeypatch.setattr(main, "campaign_source_ids", lambda *_: ({"444": "222", "555": "333"}, {"222", "333"}))
    monkeypatch.setattr(main, "list_adsets_with_insights", lambda *_: [
        {"adset_id": "222", "name": "Blue audience AdSet"},
        {"adset_id": "333", "name": "Red audience AdSet"},
    ])
    monkeypatch.setattr(main, "list_ads_for_adsets", lambda *_: {"222": ["444"], "333": ["555"]})
    return main


def tracked_order(order_id, timestamp="2026-08-25T12:00:00Z", **tags):
    return {"order_id": order_id, "processed_at": timestamp,
            **order_source_fields([{"name": k, "value": v} for k, v in tags.items()], None)}


def test_collection_and_product_campaigns_have_identical_utm_attribution(api, monkeypatch):
    rows = [
        {"order_id": "1", "campaign_id": "111", "utm": {"utm_campaign": "111"}},
        {"order_id": "2", "campaign_id": "111", "utm": {"utm_content": "Blue audience"}},
        {"order_id": "3", "campaign_id": "111", "ad_id": "555"},
        {"order_id": "4", "adset_id": "222"},
        {"order_id": "5", "ad_id": "444"},
        {"order_id": "6", "campaign_id": "999"},
        {"order_id": "7"},
    ]
    monkeypatch.setattr(api, "list_orders_with_utms_processed", lambda *_, **__: rows)
    product = asyncio.run(api.api_campaign_adset_orders("111", "2026-08-25", "2026-08-31", store="irrakids", mapping_kind="product"))
    collection = asyncio.run(api.api_campaign_adset_orders("111", "2026-08-25", "2026-08-31", store="irrakids", mapping_kind="collection"))
    assert product == collection
    assert {key: value["count"] for key, value in collection["data"].items()} == {"__campaign__": 1, "222": 3, "333": 1}
    assert {o["order_id"] for bucket in collection["data"].values() for o in bucket["orders"]} == {"1", "2", "3", "4", "5"}


def test_collection_endpoint_uses_campaign_orders_and_the_mapped_store(api, monkeypatch):
    calls = []

    def orders(start, end, **kwargs):
        calls.append(("orders", start, end, kwargs))
        return [
            tracked_order("1", pt_collection_id="77", utm_campaign="111"),
            tracked_order("2", pt_collection_id="77", ad_id="555", pt_order_channel="whatsapp"),
            tracked_order("3", pt_collection_id="77", utm_campaign="999"),
        ]

    def products(collection_id, **kwargs):
        calls.append(("collection", collection_id, kwargs))
        return [101, 202, 303]

    def order_products(ids, **kwargs):
        calls.append(("products", ids, kwargs))
        assert set(ids) == {"1", "2"}
        return {"1": ["101", "202"], "2": ["202"]}

    monkeypatch.setattr(api, "list_collection_source_orders", orders)
    monkeypatch.setattr(api, "list_product_ids_in_collection", products)
    monkeypatch.setattr(api, "get_order_product_ids", order_products)
    result = asyncio.run(api.api_campaign_collection_orders("111", "77", "2026-08-25", "2026-08-31", store="irranova"))
    assert "error" not in result
    assert result["data"]["campaign_count"] == 2
    assert result["data"]["source_count"] == 2
    assert result["data"]["channel_counts"]["whatsapp"] == 1
    assert result["data"]["tagged_collection_count"] == 3
    assert {pid: p["count"] for pid, p in result["data"]["products"].items()} == {"101": 1, "202": 2, "303": 0}
    assert all(call[-1]["store"] == "irranova" for call in calls)
    assert ("orders", "2026-08-25", "2026-08-31", {"store": "irranova"}) in calls


def test_collection_endpoint_surfaces_line_item_failures(api, monkeypatch):
    monkeypatch.setattr(api, "list_collection_source_orders", lambda *_, **__: [tracked_order("1", campaign_id="111", pt_collection_id="77")])
    monkeypatch.setattr(api, "list_product_ids_in_collection", lambda *_, **__: [101])

    def fail(*_, **__):
        raise RuntimeError("Shopify unavailable")

    monkeypatch.setattr(api, "get_order_product_ids", fail)
    result = asyncio.run(api.api_campaign_collection_orders("111", "77", "2026-08-25", "2026-08-31", store="irrakids"))
    assert result == {"error": "Shopify unavailable", "data": {}}


def test_overlapping_collections_and_several_campaigns_do_not_share_conversions(api, monkeypatch):
    rows = [
        tracked_order("1", pt_collection_id="77", utm_campaign="111", pt_order_channel="storefront"),
        tracked_order("2", pt_collection_id="88", utm_campaign="111"),
        tracked_order("3", pt_collection_id="77", pt_order_channel="whatsapp"),
        tracked_order("4", pt_collection_id="77", utm_campaign="999"),
        tracked_order("5", ad_id="444", pt_order_channel="whatsapp"),
        tracked_order("6", pt_order_channel="whatsapp"),
        tracked_order("7", pt_collection_id="invalid", adset_id="222"),
        tracked_order("8", utm_campaign="111", pt_touch_at="2026-08-15T00:00:00Z"),
        tracked_order("9", utm_campaign="999", ad_id="444"),
    ]
    monkeypatch.setattr(api, "list_collection_source_orders", lambda *a, **kw: rows + rows[:1])
    def periods(store, campaign, collection):
        assert store == "irrakids"
        return [("2026-08-20T00:00:00Z", None)] if (campaign, collection) == ("111", "77") else []
    monkeypatch.setattr(api.db, "collection_mapping_periods", periods)
    monkeypatch.setattr(api, "list_product_ids_in_collection", lambda *a, **kw: pytest.fail("Summary requested catalog membership"))
    def summary(campaign, collection):
        return asyncio.run(api.api_campaign_collection_orders(campaign, collection, "2026-08-25", "2026-08-31",
                                                              store="irrakids", summary_only=True))["data"]
    a, b, other = summary("111", "77"), summary("111", "88"), summary("999", "77")
    assert (a["source_count"], b["source_count"], other["source_count"]) == (2, 1, 1)
    assert a["channel_counts"] == {"storefront": 1, "whatsapp": 1, "unknown": 0}
    assert a["daily_counts"] == {"2026-08-25": 2}
    assert a["collection_only_count"] == other["collection_only_count"] == 1
    assert a["unattributed_whatsapp_count"] == 1
    assert a["tagged_collection_count"] == 3 and a["tagged_collection_channels"]["whatsapp"] == 1
    assert "orders" not in a


def test_new_touch_and_whatsapp_snapshot_do_not_merge_earlier_visits():
    visits = {"lastVisit": {"landingPage": "/collections/b?utm_campaign=222"},
              "firstVisit": {"landingPage": "/collections/a?pt_collection_id=77&utm_campaign=111"}}
    native = order_source_fields([], "web", journey=visits)
    assert (native["collection_id"], native["campaign_id"], native["order_channel"]) == (None, "222", "storefront")
    explicit = order_source_fields([{"key":"pt_collection_id","value":"99"}], "web", journey=visits)
    assert (explicit["collection_id"], explicit["campaign_id"]) == ("99", None)
    chat = order_source_fields([{"name": "pt_order_channel", "value": "whatsapp"}], None, journey=visits)
    assert (chat["campaign_id"], chat["collection_id"], chat["order_channel"]) == (None, None, "whatsapp")


def test_native_cart_order_retains_the_paid_ids_in_its_own_landing_url():
    fields = order_source_fields([
        {"key": "pt_collection_id", "value": "77"}, {"key": "pt_order_channel", "value": "storefront"},
        {"key": "pt_touch_at", "value": "2026-11-20T19:00:00Z"},
        {"key": "full_url", "value": "https://shop.example/ar/collections/a?utm_campaign=111&ad_id=444"},
    ], "web", "/products/shared?utm_campaign=222&pt_collection_id=88")
    assert (fields["collection_id"], fields["campaign_id"], fields["ad_id"]) == ("77", "111", "444")
    ambiguous = order_source_fields([], "web", "/?pt_collection_id=77&pt_collection_id=88&utm_campaign=111")
    assert ambiguous["collection_id"] is None and ambiguous["has_collection_tag"]


def test_saved_mapping_history_is_exclusive_at_remap_and_clear(monkeypatch, tmp_path):
    from datetime import datetime
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app import db

    engine = create_engine("sqlite:///" + (tmp_path / "mappings.db").as_posix())
    db.Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    changes = iter(datetime(2026, 8, day, 12) for day in (10, 20, 30, 31))
    monkeypatch.setattr(db, "_now", lambda: next(changes))
    try:
        db.upsert_campaign_mapping("one", "111", "collection", "77")
        db.upsert_campaign_mapping("one", "111", "collection", "77")
        db.upsert_campaign_mapping("one", "111", "collection", "88")
        assert db.delete_campaign_mapping("one", "111")
        assert not db.delete_campaign_mapping("one", "111")
        db.upsert_campaign_mapping("two", "111", "collection", "77")
        a = db.collection_mapping_periods("one", "111", "77")
        b = db.collection_mapping_periods("one", "111", "88")
        assert a == [(None, "2026-08-20T12:00:00Z")]
        assert b == [("2026-08-20T12:00:00Z", "2026-08-30T12:00:00Z")]
        assert db.collection_mapping_periods("two", "111", "77") == [(None, None)]
        assert db.collection_mapping_periods("two", "111", "99") == []
        rows = [
            tracked_order("0", timestamp="2026-08-05T12:00:00Z", campaign_id="111", pt_touch_at="2026-08-05T11:00:00Z"),
            tracked_order("1", campaign_id="111", pt_touch_at="2026-08-19T23:00:00Z"),
            tracked_order("2", campaign_id="111", pt_touch_at=b[0][0]),
        ]
        assert [o["order_id"] for o in collection_source_report(rows, "111", "77", a, {}, set())["orders"]] == ["0", "1"]
        assert [o["order_id"] for o in collection_source_report(rows, "111", "88", b, {}, set())["orders"]] == ["2"]
        assert [o["order_id"] for o in collection_source_report(rows, "111", "77", db.collection_mapping_periods("two", "111", "77"), {}, set())["orders"]] == ["0", "1", "2"]
    finally:
        engine.dispose()


def test_collection_mapping_retains_orders_across_product_toggle_and_before_first_map(monkeypatch, tmp_path):
    from datetime import datetime
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app import db

    engine = create_engine("sqlite:///" + (tmp_path / "toggle.db").as_posix())
    db.Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    changes = iter(datetime(2026, 12, 9, 0, minute) for minute in (22, 24, 26, 30))
    monkeypatch.setattr(db, "_now", lambda: next(changes))
    try:
        db.upsert_campaign_mapping("irrakids", "120252957760370283", "collection", "669069836664")
        db.upsert_campaign_mapping("irrakids", "120252957760370283", "product", "669069836664")
        db.upsert_campaign_mapping("irrakids", "120252957760370283", "collection", "669069836664")
        periods = db.collection_mapping_periods("irrakids", "120252957760370283", "669069836664")
        assert periods == [(None, None)]
        rows = [
            tracked_order("early", timestamp="2026-12-04T16:45:31Z", campaign_id="120252957760370283", pt_touch_at="2026-12-04T16:41:40Z"),
            tracked_order("gap", timestamp="2026-12-09T00:25:00Z", campaign_id="120252957760370283", pt_touch_at="2026-12-09T00:24:30Z"),
            tracked_order("other_coll", timestamp="2026-12-05T10:00:00Z", campaign_id="120252957760370283", pt_collection_id="999999"),
        ]
        report = collection_source_report(rows, "120252957760370283", "669069836664", periods, {}, set())
        assert [o["order_id"] for o in report["orders"]] == ["early", "gap"]
    finally:
        engine.dispose()


def test_reader_uses_whole_local_days_all_pages_and_excludes_test_and_cancelled(monkeypatch):
    from app.integrations import collection_orders as reader

    calls = []
    def fetch(store, _query, variables, **kwargs):
        calls.append((store, variables.copy()))
        stamp = "2026-08-20T23:05:00Z"  # August 21 in Casablanca
        def node(oid, **kw):
            return {"id": f"gid://shopify/Order/{oid}", "processedAt": stamp, **kw}
        if not variables["after"]:
            return {"orders": {"nodes": [node(1), node(2, test=True), node(3, cancelledAt=stamp)],
                               "pageInfo": {"hasNextPage": True, "endCursor": "page2"}}}
        return {"orders": {"nodes": [node(4), node(5, processedAt="2026-08-21T23:00:00Z")],
                           "pageInfo": {"hasNextPage": False}}}
    monkeypatch.setattr(reader.shopify, "_gql_store_once", fetch)
    rows = reader.list_collection_source_orders("2026-08-21", "2026-08-21", store="two")
    assert [row["order_id"] for row in rows] == ["1", "4"]
    assert [variables["after"] for _, variables in calls] == [None, "page2"]
    assert all(store == "two" for store, _ in calls)
    assert "2026-08-20T23:00:00+00:00" in calls[0][1]["query"]


def test_reader_falls_back_to_complete_rest_and_rejects_partial_sources(monkeypatch):
    from app.integrations import collection_orders as reader
    def graph_unavailable(*a, **kw):
        raise RuntimeError("GraphQL unavailable")
    monkeypatch.setattr(reader.shopify, "_gql_store_once", graph_unavailable)
    attrs = [{"name": "pt_collection_id", "value": "77"}, {"name": "pt_order_channel", "value": "whatsapp"}]
    pages = [Response([{"id": 1, "processed_at": "2026-11-21T12:00:00Z", "note_attributes": attrs}], "next"), Response([])]
    monkeypatch.setattr(reader.shopify, "_rest_get_store_raw_once", lambda *a, **kw: pages.pop(0))
    [order] = reader.list_collection_source_orders("2026-11-21", "2026-11-21", store="one")
    assert (order["order_channel"], order["collection_id"], order["store"]) == ("whatsapp", "77", "one")
    pages.append(Response([], "next"))
    with pytest.raises(RuntimeError, match="full date range"):
        reader.list_collection_source_orders("2026-11-21", "2026-11-21", store="one")


def test_source_outage_does_not_become_zero(api, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("Shopify unavailable")
    monkeypatch.setattr(api, "list_collection_source_orders", fail)
    result = asyncio.run(api.api_campaign_collection_orders("111", "77", "2026-08-25", "2026-08-31", summary_only=True))
    assert result == {"data": {}, "error": "Shopify unavailable"}


def test_landing_tags_preserve_collection_language_query_and_fragment():
    url = campaign_landing_url("https://shop.example/ar/collections/new?pt_collection_id=77&filter=x&filter=y&campaign_id=old#ad",
                               "111", "paid_social", "blue shoes")
    parsed = urlparse(url)
    assert parsed.fragment == "ad" and parsed.path == "/ar/collections/new"
    assert parse_qs(parsed.query) == {"pt_collection_id":["77"], "filter":["x","y"], "utm_source":["meta"],
                                      "utm_campaign":["111"], "utm_medium":["paid_social"], "utm_content":["blue shoes"]}
