"""Read a complete, store-scoped order window for collection reporting."""

from datetime import datetime, timedelta
from time import monotonic
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from app.ads_attribution import REPORT_TIMEZONE, collection_report_bounds, order_source_fields
from app.integrations import shopify_client as shopify


SOURCE_QUERY = """
query CollectionOrderSources($query: String!, $after: String) {
  orders(first: 100, after: $after, query: $query, sortKey: PROCESSED_AT) {
    nodes {
      id name processedAt cancelledAt test sourceName landingPageUrl
      customAttributes { key value }
      currentTotalPriceSet { shopMoney { amount currencyCode } }
      customerJourneySummary {
        lastVisit { occurredAt landingPage utmParameters { campaign source medium content term } }
        firstVisit { occurredAt landingPage utmParameters { campaign source medium content term } }
      }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""


def collection_report_zone():
    name = shopify.current_reporting_timezone()
    return ZoneInfo(name) if name else REPORT_TIMEZONE


def _page_timeout(deadline):
    remaining = deadline - monotonic()
    if remaining < 1:
        raise TimeoutError("The Shopify order window did not finish")
    return min(25, int(remaining))


def _graphql_orders(store, lower, upper, deadline):
    search = f"processed_at:>='{lower}' processed_at:<'{upper}'"
    after = None
    cursors = set()
    while True:
        data = shopify._gql_store_once(store, SOURCE_QUERY, {"query": search, "after": after}, timeout=_page_timeout(deadline))
        connection = data["orders"]
        for node in connection["nodes"]:
            if node.get("cancelledAt") or node.get("test"):
                continue
            money = ((node.get("currentTotalPriceSet") or {}).get("shopMoney") or {})
            yield {
                "order_id": str(node["id"]).rsplit("/", 1)[-1], "name": node.get("name"),
                "processed_at": node["processedAt"], "total_price": float(money.get("amount") or 0),
                "currency": money.get("currencyCode"), "store": store,
                **order_source_fields(node.get("customAttributes"), node.get("sourceName"),
                                      node.get("landingPageUrl"), node.get("customerJourneySummary")),
            }
        page = connection["pageInfo"]
        if not page["hasNextPage"]:
            return
        after = page.get("endCursor")
        if not after or after in cursors:
            raise ValueError("Incomplete Shopify order pagination")
        cursors.add(after)


def _rest_orders(store, lower, upper, deadline):
    params = {
        "status": "any", "limit": 250, "order": "processed_at asc", "processed_at_min": lower,
        "processed_at_max": (datetime.fromisoformat(upper) - timedelta(microseconds=1)).isoformat(),
        "fields": "id,name,processed_at,cancelled_at,test,source_name,landing_site,note_attributes,current_total_price,total_price,currency",
    }
    cursors = set()
    while True:
        response = shopify._rest_get_store_raw_once(store, "/orders.json?" + urlencode(params), timeout=_page_timeout(deadline))
        for order in response.json()["orders"]:
            if order.get("cancelled_at") or order.get("test"):
                continue
            yield {
                "order_id": str(order["id"]), "name": order.get("name"), "processed_at": order["processed_at"],
                "total_price": float(order.get("current_total_price", order.get("total_price")) or 0), "currency": order.get("currency"), "store": store,
                **order_source_fields(order.get("note_attributes"), order.get("source_name"), order.get("landing_site")),
            }
        link = response.headers.get("Link") or ""
        after = shopify._parse_link_next(link)
        if not after:
            if 'rel="next"' in link:
                raise ValueError("Incomplete Shopify order pagination")
            return
        if after in cursors:
            raise ValueError("Repeated Shopify order cursor")
        cursors.add(after)
        params = {"page_info": after, "limit": 250}


def list_collection_source_orders(start: str, end: str, *, store: str | None):
    lower, upper = collection_report_bounds(start, end, report_timezone=collection_report_zone())
    lo, hi = datetime.fromisoformat(lower), datetime.fromisoformat(upper)
    deadline = monotonic() + 230
    for reader in (_graphql_orders, _rest_orders):
        try:
            return [row for row in reader(store, lower, upper, deadline)
                    if lo <= datetime.fromisoformat(row["processed_at"].replace("Z", "+00:00")) < hi]
        except Exception as exc:
            if reader is _rest_orders:
                raise RuntimeError("Shopify order sources are unavailable for the full date range") from exc
