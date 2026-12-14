"""Order-level source attribution for Ads Manager collection launches."""

from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo


REPORT_TIMEZONE = ZoneInfo("Africa/Casablanca")
META_ID_TAGS = "campaign_id={{campaign.id}}&adset_id={{adset.id}}&ad_id={{ad.id}}"
TRACKING_KEYS = (
    "pt_collection_id", "campaign_id", "adset_id", "ad_id",
    "utm_campaign", "utm_source", "utm_medium", "utm_term", "utm_content", "utm_id",
)


def campaign_landing_url(url: str, campaign_id: str, medium: str, content: str) -> str:
    """Preserve the collection and destination parameters when adding campaign UTMs."""
    parsed = urlsplit(url)
    tags = {"utm_source": "meta", "utm_medium": medium, "utm_campaign": campaign_id, "utm_content": content}
    # Meta supplies the actual IDs in creative.url_tags, including after duplication.
    replaced = set(tags) | {"campaign_id", "adset_id", "ad_id"}
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k not in replaced]
    return parsed._replace(query=urlencode([*query, *tags.items()])).geturl()


def collection_report_bounds(start: str, end: str, *, report_timezone: ZoneInfo = REPORT_TIMEZONE) -> tuple[str, str]:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last:
        raise ValueError("The end date must be on or after the start date")
    return tuple(
        datetime.combine(day, time.min, report_timezone).astimezone(timezone.utc).isoformat()
        for day in (first, last + timedelta(days=1))
    )


def _instant(value):
    try:
        timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return timestamp if timestamp.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def _id(value):
    value = str(value or "").strip()
    return value if value.isascii() and value.isdecimal() and not value.startswith("0") and len(value) <= 20 else None


def _tracking_query(url):
    try:
        query = parse_qs(urlsplit(url or "").query)
        return {k: values[0] if len(set(values)) == 1 else None for k, values in query.items() if k in TRACKING_KEYS}
    except ValueError:
        return {}


def _auto_id(values, *keys):
    for key in keys:
        candidate = _id(values.get(key))
        if candidate and len(candidate) >= 15:
            return candidate
    return None


def order_source_fields(attributes, source_name, landing_url=None, journey=None):
    """Select one visit. Never combine a collection on one click with an ad on another."""
    attrs = {str(a.get("key") or a.get("name") or "").lower(): a["value"]
             for a in attributes or [] if isinstance(a, dict) and a.get("value")}
    recorded_channel = str(attrs.get("pt_order_channel") or "").lower()
    channel = recorded_channel
    if channel not in {"whatsapp", "storefront"}:
        channel = "storefront" if source_name == "web" else "unknown"
    captured = {key: attrs[key] for key in TRACKING_KEYS if attrs.get(key)}
    touch_at = attrs.get("pt_touch_at")
    order_url = attrs.get("full_url") or attrs.get("landing_site") or attrs.get("landing_page") or attrs.get("url")
    url_fields = _tracking_query(order_url)
    # The native cart form attaches the paid parameters as one URL alongside its
    # collection and time. Accept it only when its fields agree with the snapshot.
    if all(url_fields[k] == captured[k] for k in captured.keys() & url_fields.keys()):
        captured = {**url_fields, **captured}
    # Modern order attributes are an explicit checkout snapshot. In particular,
    # an untracked conversation must never inherit an online-store visit.
    if not captured and recorded_channel not in {"whatsapp", "storefront"}:
        last_visit = (journey or {}).get("lastVisit") or {}
        first_visit = (journey or {}).get("firstVisit") or {}
        for visit in (last_visit, {"landingPage": landing_url}, first_visit):
            captured = _tracking_query(visit.get("landingPage"))
            for name, value in (visit.get("utmParameters") or {}).items():
                key = f"utm_{name}"
                if key in TRACKING_KEYS and value:
                    captured.setdefault(key, value)
            if captured:
                touch_at = visit.get("occurredAt") or touch_at
                break
    return {
        "collection_id": _id(captured.get("pt_collection_id")),
        # A malformed explicit marker cannot fall back to an unrelated mapping.
        "has_collection_tag": "pt_collection_id" in captured,
        "campaign_id": _id(captured.get("campaign_id")) or _id(captured.get("utm_campaign")) or _auto_id(captured, "utm_source"),
        "adset_id": _id(captured.get("adset_id")) or _auto_id(captured, "utm_medium", "utm_term"),
        "ad_id": _id(captured.get("ad_id")) or _auto_id(captured, "utm_content"),
        "order_channel": channel,
        "touch_at": touch_at,
        "utm": {key: value for key, value in captured.items() if key.startswith("utm_") and value},
    }


def collection_source_report(rows, campaign_id, collection_id, periods, ad_to_adset, campaign_adsets, *, report_timezone=REPORT_TIMEZONE):
    intervals = []
    for raw_start, raw_end in periods:
        start = None if raw_start is None else _instant(raw_start)
        end = None if raw_end is None else _instant(raw_end)
        if (raw_start is not None and start is None) or (raw_end is not None and end is None):
            continue
        intervals.append((start, end))
    channels = dict.fromkeys(("storefront", "whatsapp", "unknown"), 0)
    collection_only_channels = channels.copy()
    tagged_channels = channels.copy()
    daily = {}
    orders = []
    unattributed_whatsapp = 0
    campaign_count = 0
    seen = set()
    for row in rows:
        order_id = str(row.get("order_id") or "")
        if not order_id or order_id in seen:
            continue
        seen.add(order_id)
        tagged = row.get("collection_id") == collection_id
        channel = row.get("order_channel") or "unknown"
        if tagged:
            tagged_channels[channel] += 1
        row_campaign = row.get("campaign_id")
        ad_id = row.get("ad_id")
        adset = row.get("adset_id")
        parent = ad_to_adset.get(ad_id)
        if not (row_campaign or ad_id or adset):
            if tagged:
                collection_only_channels[channel] += 1
            if channel == "whatsapp" and not row.get("collection_id"):
                unattributed_whatsapp += 1
            continue
        if row_campaign:
            if row_campaign != campaign_id:
                continue
        elif not parent and adset not in campaign_adsets:
            continue
        # Inconsistent ad/ad-set pairs without an explicit campaign are ambiguous.
        if not row_campaign and ad_id and adset and parent != adset:
            continue
        campaign_count += 1
        processed_at = _instant(row.get("processed_at"))
        if not tagged:
            instant = _instant(row["touch_at"]) if row.get("touch_at") else processed_at
            if row.get("has_collection_tag") or row.get("collection_id") or not instant or not processed_at or instant > processed_at:
                continue
            if not any((start is None or start <= instant) and (end is None or instant < end) for start, end in intervals):
                continue
        order = dict(row, adset_id=parent or adset or "__campaign__",
                     attribution_basis="collection_tag" if tagged else "campaign_mapping")
        orders.append(order)
        channels[channel] += 1
        if processed_at:
            day = processed_at.astimezone(report_timezone).date().isoformat()
            daily[day] = daily.get(day, 0) + 1
    return {
        "orders": orders,
        "source_count": len(orders), "collection_count": len(orders), "campaign_count": campaign_count,
        "collection_only_count": sum(collection_only_channels.values()), "collection_only_channels": collection_only_channels,
        "unattributed_whatsapp_count": unattributed_whatsapp,
        "tagged_collection_count": sum(tagged_channels.values()), "tagged_collection_channels": tagged_channels,
        "channel_counts": channels, "daily_counts": daily,
    }


def collection_product_breakdown(product_ids, source_orders, order_products):
    """Product rows describe what was bought within the already attributed orders."""
    products = {str(pid): {"count": 0, "orders": []} for pid in product_ids}
    for order in source_orders:
        for pid in set(order_products.get(str(order["order_id"]), [])) & products.keys():
            products[pid]["count"] += 1
            products[pid]["orders"].append(order)
    return {"product_ids": list(products), "products": products}
