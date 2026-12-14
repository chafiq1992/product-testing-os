import html, os, json, re, time, requests
import hashlib
import math
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from email.utils import parsedate_to_datetime
from threading import RLock
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, quote_plus, urlparse
from zoneinfo import ZoneInfo
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential
from app.ads_attribution import META_ID_TAGS, campaign_landing_url
from dotenv import load_dotenv
from app.tenant_context import current_workspace
load_dotenv()


def _timed_meta_request(method: str, url: str, **kw):
    """``requests.<verb>`` wrapper that records a system_health sample on the ``meta`` provider."""
    import inspect as _inspect
    try:
        from app.system_health import record as _sh_record
    except Exception:
        _sh_record = None  # type: ignore

    op_name = method
    try:
        frame = _inspect.currentframe()
        if frame and frame.f_back:
            op_name = frame.f_back.f_code.co_name or method
    except Exception:
        op_name = method

    started = time.perf_counter()
    ok = True
    err = None
    try:
        r = requests.request(method, url, **kw)
        try:
            sc = int(getattr(r, "status_code", 0) or 0)
            if sc >= 500:
                ok = False
                err = f"HTTP {sc}"
            elif sc == 429:
                ok = False
                err = "HTTP 429 (rate-limited)"
        except Exception:
            pass
        return r
    except BaseException as e:
        ok = False
        err = f"{type(e).__name__}: {e}"
        raise
    finally:
        if _sh_record is not None:
            try:
                ms = (time.perf_counter() - started) * 1000.0
                _sh_record("meta", op_name, ms, ok, error=err)
            except Exception:
                pass

ACCESS = os.getenv("META_ACCESS_TOKEN", "")
_connection_token: ContextVar[str | None] = ContextVar("meta_connection_token", default=None)


def _active_token() -> str:
    token = _connection_token.get()
    if token:
        return token
    # A Sendo merchant workspace may only use its own connection. The env token
    # belongs to the operator's stores, so falling back to it would show one
    # merchant another business's ads.
    if current_workspace():
        raise RuntimeError("Connect your Meta ad account to see your campaigns.")
    return ACCESS


def _default_account() -> str:
    """The env ad account is the operator's; a workspace must name its own."""
    return "" if current_workspace() else AD_ACCOUNT_ID


@contextmanager
def meta_access_token_scope(token: str | None):
    marker = _connection_token.set(token)
    try:
        yield
    finally:
        _connection_token.reset(marker)
AD_ACCOUNT_ID = os.getenv("META_AD_ACCOUNT_ID", "")  # numeric only, no act_
PAGE_ID = os.getenv("META_PAGE_ID", "")
PIXEL_ID = os.getenv("META_PIXEL_ID", "")
OBJECTIVE = os.getenv("META_OBJECTIVE", "TRAFFIC").upper()  # TRAFFIC (default) or CONVERSIONS/SALES
COUNTRIES = [c.strip().upper() for c in (os.getenv("META_COUNTRIES", "US").split(",")) if c.strip()]
API_VERSION = os.getenv("META_API_VERSION", "v20.0")
BASE = f"https://graph.facebook.com/{API_VERSION}"


def _redact_url(url: str) -> str:
    """Remove query parameters to avoid leaking tokens in logs."""
    try:
        return url.split("?", 1)[0]
    except Exception:
        return url

class MetaAPIError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class MetaRateLimitError(MetaAPIError):
    def __init__(self, retry_after: int):
        self.retry_after = max(1, int(retry_after))
        super().__init__(
            f"Meta has temporarily limited requests for this connection. Wait {self.retry_after} seconds before retrying.",
            retryable=False,
        )


_DETAIL_LOCK = RLock()
_DETAIL_CACHE: OrderedDict = OrderedDict()
_DETAIL_INFLIGHT: dict = {}
_META_COOLDOWNS: OrderedDict = OrderedDict()
_DETAIL_CACHE_TTL = 300
_DETAIL_CACHE_LIMIT = 512
_DETAIL_INFLIGHT_LIMIT = 128


def _connection_key() -> tuple:
    # Never retain credentials in cache keys. Workspaces remain distinct even
    # when an operator deliberately uses the same token for two connections.
    return (current_workspace(), BASE, hashlib.sha256(_active_token().encode()).hexdigest())


def meta_cache_identity() -> str:
    """Opaque cache namespace shared by HTTP endpoint and integration caches."""
    return hashlib.sha256(json.dumps(_connection_key(), separators=(",", ":")).encode()).hexdigest()


def _check_meta_cooldown(key: tuple):
    with _DETAIL_LOCK:
        until = _META_COOLDOWNS.get(key, 0)
        remaining = until - time.monotonic()
        if remaining > 0:
            raise MetaRateLimitError(math.ceil(remaining))
        _META_COOLDOWNS.pop(key, None)


def _start_meta_cooldown(key: tuple, retry_after: int):
    with _DETAIL_LOCK:
        _META_COOLDOWNS[key] = max(_META_COOLDOWNS.get(key, 0), time.monotonic() + retry_after)
        _META_COOLDOWNS.move_to_end(key)
        while len(_META_COOLDOWNS) > _DETAIL_CACHE_LIMIT:
            _META_COOLDOWNS.popitem(last=False)


def invalidate_campaign_detail_cache(campaign_id: str | None = None):
    """Invalidate this connection's metadata after a confirmed status write."""
    scope = _connection_key()
    cid = str(campaign_id) if campaign_id is not None else None
    with _DETAIL_LOCK:
        for key in list(_DETAIL_CACHE):
            if key[:3] == scope and (cid is None or key[-1] == cid):
                del _DETAIL_CACHE[key]
        for key, flight in _DETAIL_INFLIGHT.items():
            if key[:3] == scope and (cid is None or key[-1] == cid):
                # A read started before the status change cannot repopulate
                # the cache with the previous status after invalidation.
                flight["invalidated"] = True


def _cached_campaign_detail(kind: str, campaign_id: str, loader):
    key = (*_connection_key(), kind, str(campaign_id))
    now = time.monotonic()
    with _DETAIL_LOCK:
        cached = _DETAIL_CACHE.get(key)
        if cached is not None and cached[0] > now:
            _DETAIL_CACHE.move_to_end(key)
            return deepcopy(cached[1])
        _DETAIL_CACHE.pop(key, None)
        flight = _DETAIL_INFLIGHT.get(key)
        owner = flight is None
        if owner:
            # Bound outstanding state even when many different rows are open.
            if len(_DETAIL_INFLIGHT) >= _DETAIL_INFLIGHT_LIMIT:
                flight = None
            else:
                flight = {"future": Future(), "invalidated": False}
                _DETAIL_INFLIGHT[key] = flight
    if flight is None:
        return loader()
    if not owner:
        return deepcopy(flight["future"].result(timeout=60))
    try:
        value = loader()
        with _DETAIL_LOCK:
            if not flight["invalidated"]:
                _DETAIL_CACHE[key] = (time.monotonic() + _DETAIL_CACHE_TTL, deepcopy(value))
                _DETAIL_CACHE.move_to_end(key)
                while len(_DETAIL_CACHE) > _DETAIL_CACHE_LIMIT:
                    _DETAIL_CACHE.popitem(last=False)
            flight["future"].set_result(value)
        return deepcopy(value)
    except BaseException as exc:
        flight["future"].set_exception(exc)
        raise
    finally:
        with _DETAIL_LOCK:
            _DETAIL_INFLIGHT.pop(key, None)


def _retryable_status_error(exc: BaseException) -> bool:
    return isinstance(exc, (requests.ConnectionError, requests.Timeout)) or (
        isinstance(exc, MetaAPIError) and exc.retryable
    )


def _format_meta_error(r: requests.Response, url: str, verb: str) -> RuntimeError:
    """Create a user-friendly error while avoiding leaking sensitive data."""
    safe_url = _redact_url(url)
    retryable = r.status_code >= 500
    try:
        payload = r.json()
        err = (payload.get("error") or {}) if isinstance(payload, dict) else {}
        if not isinstance(err, dict):
            err = {}
    except Exception:
        err = {}
    if r.status_code == 429 or err.get("code") in (4, 17, 32, 613, 80000, 80001, 80002, 80003, 80004, 80005, 80006) or err.get("error_subcode") == 2446079:
        retry_after = 60
        try:
            header = (getattr(r, "headers", {}) or {}).get("Retry-After")
            if header:
                try:
                    retry_after = max(60, int(float(header)))
                except (ValueError, TypeError):
                    retry_after = max(60, int(parsedate_to_datetime(header).timestamp() - time.time()))
        except Exception:
            pass
        return MetaRateLimitError(retry_after)
    # Default fallback body
    body_text = None
    try:
        payload = r.json()
        err = payload.get("error") or {}
        retryable = retryable or err.get("is_transient") is True
        err_msg = err.get("message") or ""
        err_type = err.get("type") or ""
        err_code = err.get("code")

        # Special-case common permission error from Marketing API
        if r.status_code == 403 and err_code == 200:
            hint = (
                "Meta permissions error: The ad account owner must grant the required Marketing API permission "
                f"to the app/user for ad account act_{AD_ACCOUNT_ID}. Ensure: "
                "1) The access token belongs to a user or system user with access to the ad account; "
                "2) The app is in Live mode (or using a system user token); "
                "3) The app has the Marketing API permissions approved or you're using a Business System User token "
                "assigned to the ad account."
            )
            return MetaAPIError(hint, retryable=retryable)

        # Generic structured error with helpful fields when available
        user_msg = err.get("error_user_msg")
        subcode = err.get("error_subcode")
        error_data = err.get("error_data")
        parts = [p for p in [err_msg, user_msg] if p]
        suffix = f" (subcode {subcode})" if subcode else ""
        if error_data and isinstance(error_data, dict):
            blame = error_data.get("blame_field") or error_data.get("blame_field_specs")
            if blame:
                parts.append(f"Field: {blame}")
        summary = "; ".join(parts) or (payload if isinstance(payload, str) else "")
        return MetaAPIError(f"Meta API {verb} error {r.status_code} at {safe_url}: {summary}{suffix}", retryable=retryable)
    except Exception:
        try:
            body_text = r.text
        except Exception:
            body_text = "<no body>"
        return MetaAPIError(f"Meta API {verb} error {r.status_code} at {safe_url}: {body_text}", retryable=retryable)

def _post(path: str, payload: dict, files=None):
    payload = {**payload, "access_token": _active_token()}
    url = f"{BASE}/{path}"
    try:
        r = _timed_meta_request("POST", url, data=payload, files=files, timeout=120)
        r.raise_for_status()
        return r.json()
    except requests.HTTPError as e:
        error = _format_meta_error(r, url, "POST")
        if isinstance(error, MetaRateLimitError):
            _start_meta_cooldown(_connection_key(), error.retry_after)
        raise error from e

def _get(path: str, params: dict | None = None):
    key = _connection_key()
    _check_meta_cooldown(key)
    params = {**(params or {}), "access_token": _active_token()}
    url = f"{BASE}/{path}"
    try:
        r = _timed_meta_request("GET", url, params=params, timeout=25)
        r.raise_for_status()
        return r.json()
    except requests.HTTPError as e:
        error = _format_meta_error(r, url, "GET")
        if isinstance(error, MetaRateLimitError):
            _start_meta_cooldown(key, error.retry_after)
        raise error from e


def list_saved_audiences() -> list[dict]:
    """Return saved audiences for the configured ad account (id, name)."""
    res = _get(f"act_{AD_ACCOUNT_ID}/saved_audiences", {"fields": "id,name,description"})
    data = res.get("data") if isinstance(res, dict) else None
    if isinstance(data, list):
        return [{"id": x.get("id"), "name": x.get("name"), "description": x.get("description")} for x in data]
    return []


def _parse_float(val):
    try:
        if val is None:
            return None
        if isinstance(val, (int, float)):
            return float(val)
        s = str(val).strip()
        if not s:
            return None
        return float(s)
    except Exception:
        return None


def _action_count(actions: list | None, candidates: list[str]) -> float:
    try:
        for a in (actions or []):
            if (a or {}).get("action_type") in candidates:
                v = _parse_float((a or {}).get("value"))
                return float(v or 0)
    except Exception:
        pass
    return 0.0


def _today_in_tz(tz_name: str | None):
    """Return today's date in the given timezone, falling back gracefully."""
    try:
        if tz_name:
            return datetime.now(ZoneInfo(tz_name)).date()
    except Exception:
        pass
    try:
        return datetime.now().astimezone().date()
    except Exception:
        return datetime.utcnow().date()


# -------- Ad Account helpers --------
def _list_graph_edge_all(path: str, params: dict | None = None, *, max_pages: int = 20) -> list[dict]:
    """Read every page from a Graph API edge without following token-bearing URLs."""
    base_params = dict(params or {})
    rows: list[dict] = []
    after: str | None = None
    seen_cursors: set[str] = set()
    deadline = time.monotonic() + 45

    for _ in range(max(1, int(max_pages or 1))):
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Meta page limit exceeded the time budget for {path}")
        page_params = dict(base_params)
        if after:
            page_params["after"] = after
        res = _get(path, page_params)
        if not isinstance(res, dict):
            raise MetaAPIError(f"Meta returned an invalid page for {path}")
        data = res.get("data")
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise MetaAPIError(f"Meta returned an invalid page for {path}")
        rows.extend(data)

        paging = res.get("paging") if isinstance(res.get("paging"), dict) else {}
        next_url = str((paging or {}).get("next") or "")
        if not next_url:
            break
        cursors = (paging or {}).get("cursors") if isinstance((paging or {}).get("cursors"), dict) else {}
        next_after = str((cursors or {}).get("after") or "")
        if not next_after:
            try:
                next_after = str(dict(parse_qsl(urlparse(next_url).query)).get("after") or "")
            except Exception:
                next_after = ""
        if not next_after or next_after in seen_cursors:
            raise MetaAPIError(f"Meta returned incomplete pagination for {path}")
        seen_cursors.add(next_after)
        after = next_after
    else:
        if after:
            raise RuntimeError(f"Meta page limit exceeded for {path}")
    return rows


def campaign_source_ids(campaign_id: str):
    """Look up exact parents without requesting ad performance for every ad set."""
    adsets = _list_graph_edge_all(f"{campaign_id}/adsets", {"fields": "id", "limit": 500})
    ads = _list_graph_edge_all(f"{campaign_id}/ads", {"fields": "id,adset_id", "limit": 500})
    return ({str(ad["id"]): str(ad["adset_id"]) for ad in ads if ad.get("id") and ad.get("adset_id")},
            {str(row["id"]) for row in adsets if row.get("id")})


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def get_ad_account_info(ad_account_id: str | None = None) -> dict:
    """Fetch ad account basic info: id and name."""
    acct = str(ad_account_id or _default_account())
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    if not acct:
        raise RuntimeError("META_AD_ACCOUNT_ID is not set (numeric, without 'act_').")
    res = _get(f"act_{acct}", {"fields": "id,name,account_status"})
    return {"id": res.get("id"), "name": res.get("name"), "account_status": res.get("account_status")}


def get_ad_account_timezone(ad_account_id: str) -> dict:
    """Return the ad account's reporting timezone (Meta's day boundaries)."""
    acct = str(ad_account_id or _default_account() or "").replace("act_", "")
    if not acct:
        raise RuntimeError("Missing ad account id.")
    res = _get(f"act_{acct}", {"fields": "id,timezone_name,timezone_offset_hours_utc"})
    return {
        "id": res.get("id"),
        "timezone_name": res.get("timezone_name"),
        "timezone_offset_hours_utc": res.get("timezone_offset_hours_utc"),
    }


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def list_ad_accounts(access_token: str | None = None) -> list[dict]:
    """List all ad accounts visible directly or through the token's businesses."""
    if not (access_token or _active_token()):
        raise RuntimeError("META_ACCESS_TOKEN is not set.")

    if access_token:
        with meta_access_token_scope(access_token):
            return list_ad_accounts()

    account_rows: list[dict] = []
    errors: list[Exception] = []
    account_params = {"fields": "id,name,account_status", "limit": 100}

    # Direct assignments are the fastest and most broadly permitted source.
    try:
        account_rows.extend(_list_graph_edge_all("me/adaccounts", account_params))
    except Exception as exc:
        errors.append(exc)

    # Business tokens can expose additional owned/client accounts that are not
    # included in the first direct edge response. Query each business best-effort:
    # a permission problem in one business must not hide accounts from the others.
    businesses: list[dict] = []
    try:
        businesses = _list_graph_edge_all("me/businesses", {"fields": "id,name", "limit": 100})
    except Exception as exc:
        errors.append(exc)
    for business in businesses:
        business_id = str((business or {}).get("id") or "").strip()
        if not business_id:
            continue
        for edge in ("owned_ad_accounts", "client_ad_accounts"):
            try:
                account_rows.extend({
                    **row,
                    "business_id": business_id,
                    "business_name": str((business or {}).get("name") or business_id),
                } for row in _list_graph_edge_all(f"{business_id}/{edge}", account_params))
            except Exception as exc:
                errors.append(exc)

    # Meta may return the same account as `123` and `act_123` across edges.
    # Preserve the first identifier while filling any missing metadata.
    by_id: dict[str, dict] = {}
    for row in account_rows:
        raw_id = str((row or {}).get("id") or "").strip()
        key = raw_id.lower()
        if key.startswith("act_"):
            key = key[4:]
        if not key:
            continue
        shaped = {
            "id": raw_id,
            "name": str((row or {}).get("name") or ""),
            "account_status": (row or {}).get("account_status"),
            "business_id": (row or {}).get("business_id"),
            "business_name": (row or {}).get("business_name"),
        }
        existing = by_id.get(key)
        if existing is None:
            by_id[key] = shaped
            continue
        if not existing.get("name") and shaped.get("name"):
            existing["name"] = shaped["name"]
        if existing.get("account_status") is None and shaped.get("account_status") is not None:
            existing["account_status"] = shaped["account_status"]
        if not existing.get("business_id") and shaped.get("business_id"):
            existing["business_id"] = shaped["business_id"]
            existing["business_name"] = shaped["business_name"]

    if not by_id and errors:
        raise errors[0]
    return sorted(
        by_id.values(),
        key=lambda item: (str(item.get("name") or "").casefold(), str(item.get("id") or "")),
    )


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def set_campaign_status(campaign_id: str, status: str) -> dict:
    """Set campaign status to 'ACTIVE' or 'PAUSED'. Returns API response."""
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    status = (status or "").upper()
    if status not in ("ACTIVE", "PAUSED"):
        raise RuntimeError("Invalid status. Use 'ACTIVE' or 'PAUSED'.")
    # POST to /{campaign_id}
    res = _post(f"{campaign_id}", {"status": status})
    if not isinstance(res, dict) or res.get("success") is not True:
        raise RuntimeError("Meta did not confirm the status update. Refresh the campaign before retrying.")
    invalidate_campaign_detail_cache(str(campaign_id))
    return res


def list_campaign_adsets(campaign_id: str) -> list[dict]:
    """Read every ad set without loading spend insights needed only by the UI."""
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    def load():
        rows = _list_graph_edge_all(f"{campaign_id}/adsets", {
            "fields": "id,name,effective_status,configured_status", "limit": 100,
        })
        if any(not row.get("id") for row in rows):
            raise MetaAPIError("Meta returned ad sets without their IDs.")
        return [{
            "adset_id": str(row["id"]), "name": row.get("name"),
            "status": str(row.get("effective_status") or row.get("configured_status") or "").upper(),
        } for row in rows if row.get("id")]
    return _cached_campaign_detail("adsets", campaign_id, load)


def list_adsets_with_insights(campaign_id: str, date_preset: str = "last_7d", since: str | None = None, until: str | None = None) -> list[dict]:
    """Return ad sets for a campaign with insights and current status.

    One paginated campaign-level insight read replaces one request per ad set.
    Metadata keeps zero-spend ad sets visible when Meta omits their insights.
    Any failed page raises rather than returning incomplete or zeroed metrics.
    """
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    adsets = list_campaign_adsets(campaign_id)
    if not adsets:
        return []
    params = {"level": "adset", "fields": "adset_id,spend,actions,ctr,cpp", "limit": 250}
    if since and until:
        params["time_range"] = json.dumps({"since": since, "until": until})
    else:
        params["date_preset"] = date_preset or "last_7d"
    insight_rows = _list_graph_edge_all(f"{campaign_id}/insights", params)
    if any(not row.get("adset_id") for row in insight_rows):
        raise MetaAPIError("Meta returned ad-set insights without their IDs.")
    by_id = {str(row.get("adset_id")): row for row in insight_rows if row.get("adset_id")}
    def _with_insights(meta: dict) -> dict:
        aid = meta["adset_id"]
        r = by_id.get(aid, {})
        name = meta.get("name")
        spend = _parse_float((r or {}).get("spend")) or 0.0
        ctr = _parse_float((r or {}).get("ctr"))
        cpp = _parse_float((r or {}).get("cpp"))
        actions = (r or {}).get("actions") or []
        purchases = _action_count(actions, [
            "purchase",
            "omni_purchase",
            "onsite_conversion.purchase",
            "offsite_conversion.fb_pixel_purchase",
        ])
        add_to_cart = _action_count(actions, [
            "add_to_cart",
            "omni_add_to_cart",
            "onsite_conversion.add_to_cart",
            "offsite_conversion.fb_pixel_add_to_cart",
        ])
        eff_cpp = cpp if (cpp is not None and cpp >= 0) else (spend / purchases if purchases > 0 else None)
        return {
            "adset_id": aid,
            "name": name,
            "spend": round(spend, 2),
            "purchases": int(purchases) if purchases is not None else 0,
            "cpp": round(eff_cpp, 2) if eff_cpp is not None else None,
            "ctr": round(ctr, 3) if ctr is not None else None,
            "add_to_cart": int(add_to_cart) if add_to_cart is not None else 0,
            "status": meta["status"],
        }
    return [_with_insights(row) for row in adsets]


def list_campaign_ads_by_adset(campaign_id: str) -> dict[str, list[str]]:
    """Read every ad ID once per campaign for UTM attribution."""
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    def load():
        rows = _list_graph_edge_all(f"{campaign_id}/ads", {"fields": "id,adset_id", "limit": 250})
        result: dict[str, list[str]] = {}
        for row in rows:
            aid = str(row.get("adset_id") or "")
            ad_id = str(row.get("id") or "")
            if not aid or not ad_id:
                raise MetaAPIError("Meta returned ads without their ad or ad-set IDs.")
            if ad_id not in result.setdefault(aid, []):
                result[aid].append(ad_id)
        return result
    return _cached_campaign_detail("ads", campaign_id, load)


def list_ads_for_adsets(adset_ids: list[str]) -> dict[str, list[str]]:
    """Return mapping of adset_id -> list of ad ids under that ad set."""
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    def _ids(aid: str) -> list[str]:
        rows = _list_graph_edge_all(f"{aid}/ads", {"fields": "id", "limit": 100})
        return [str(row["id"]) for row in rows if row.get("id")]

    from concurrent.futures import ThreadPoolExecutor
    ids = list(dict.fromkeys(adset_ids or []))
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(ids)))) as executor:
        futures = {aid: executor.submit(copy_context().run, _ids, aid) for aid in ids}
        return {str(aid): future.result() for aid, future in futures.items()}


_META_TRACKING_KEYS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term", "utm_id",
    "campaign_id", "adset_id", "ad_id",
}
_META_TRACKING_DISCRIMINATORS = {
    "utm_campaign", "utm_content", "utm_term", "utm_id", "campaign_id", "adset_id", "ad_id",
}


def _tracking_params_from_text(raw: str | None) -> dict[str, str]:
    """Parse Meta ``url_tags`` or a complete creative URL into tracking values."""
    text = str(raw or "").strip().lstrip("?")
    if not text:
        return {}
    query = urlparse(text).query if "://" in text else text
    out: dict[str, str] = {}
    for key, value in parse_qsl(query, keep_blank_values=False):
        normalized_key = str(key or "").strip().lower()
        normalized_value = str(value or "").strip()
        if normalized_key in _META_TRACKING_KEYS and normalized_value:
            out[normalized_key] = normalized_value
    return out


def _extract_meta_ad_tracking_params(
    ad: dict,
    *,
    campaign_id: str = "",
    adset_id: str = "",
    adset_name: str = "",
) -> dict[str, str]:
    """Extract and resolve the UTM signature configured on one Meta ad."""
    ad = ad or {}
    ad_id = str(ad.get("id") or "").strip()
    ad_name = str(ad.get("name") or "").strip()
    creative = ad.get("creative") or {}
    sources: list[str] = [str((creative or {}).get("url_tags") or "")]
    story = (creative or {}).get("object_story_spec") or {}
    link_data = story.get("link_data") or {}
    video_data = story.get("video_data") or {}
    sources.append(str(link_data.get("link") or ""))
    for child in (link_data.get("child_attachments") or []):
        sources.append(str((child or {}).get("link") or ""))
    cta_value = ((video_data.get("call_to_action") or {}).get("value") or {})
    sources.append(str(cta_value.get("link") or ""))

    params: dict[str, str] = {}
    for source in sources:
        for key, value in _tracking_params_from_text(source).items():
            params.setdefault(key, value)

    replacements = {
        "{{campaign.id}}": str(campaign_id or "").strip(),
        "{{adset.id}}": str(adset_id or "").strip(),
        "{{ad.id}}": ad_id,
        "{{adset.name}}": str(adset_name or "").strip(),
        "{{ad.name}}": ad_name,
    }
    resolved: dict[str, str] = {}
    for key, raw_value in params.items():
        value = str(raw_value or "").strip()
        for token, replacement in replacements.items():
            if replacement:
                value = value.replace(token, replacement)
        # Unknown dynamic macros cannot be compared to the resolved Shopify value.
        if value and "{{" not in value and "}}" not in value:
            resolved[key] = value
    return resolved


def meta_tracking_signature_matches(order_params: dict, signature: dict) -> bool:
    """Return true when an order contains the complete, useful Meta UTM signature."""
    normalized_order = {
        str(key or "").strip().lower(): str(value or "").strip().lower()
        for key, value in (order_params or {}).items()
        if str(key or "").strip() and str(value or "").strip()
    }
    normalized_signature = {
        str(key or "").strip().lower(): str(value or "").strip().lower()
        for key, value in (signature or {}).items()
        if str(key or "").strip() in _META_TRACKING_KEYS and str(value or "").strip()
    }
    if not normalized_signature or not any(key in _META_TRACKING_DISCRIMINATORS for key in normalized_signature):
        return False
    return all(normalized_order.get(key) == value for key, value in normalized_signature.items())


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def list_ads_with_tracking_for_adsets(
    adset_ids: list[str],
    *,
    campaign_id: str = "",
    adset_names: dict[str, str] | None = None,
) -> dict[str, list[dict]]:
    """Return ads and their exact configured UTM signatures grouped by ad set."""
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    names = adset_names or {}
    out: dict[str, list[dict]] = {}
    for raw_adset_id in (adset_ids or []):
        aid = str(raw_adset_id or "").strip()
        if not aid:
            continue
        try:
            res = _get(
                f"{aid}/ads",
                {"fields": "id,name,creative{id,url_tags,object_story_spec}", "limit": 500},
            )
            rows = (res or {}).get("data") or []
        except Exception:
            rows = []
        details: list[dict] = []
        for row in rows:
            row = row or {}
            creative = row.get("creative") or {}
            # Some Graph responses return only the creative ID for a nested field.
            if creative.get("id") and not (creative.get("url_tags") or creative.get("object_story_spec")):
                try:
                    creative = _get(str(creative.get("id")), {"fields": "id,url_tags,object_story_spec"}) or creative
                    row = {**row, "creative": creative}
                except Exception:
                    pass
            details.append({
                "ad_id": str(row.get("id") or ""),
                "ad_name": str(row.get("name") or ""),
                "utm": _extract_meta_ad_tracking_params(
                    row,
                    campaign_id=str(campaign_id or ""),
                    adset_id=aid,
                    adset_name=str(names.get(aid) or ""),
                ),
            })
        out[aid] = details
    return out


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def set_adset_status(adset_id: str, status: str) -> dict:
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    status = (status or "").upper()
    if status not in ("ACTIVE", "PAUSED"):
        raise RuntimeError("Invalid status. Use 'ACTIVE' or 'PAUSED'.")
    res = _post(f"{adset_id}", {"status": status})
    if not isinstance(res, dict) or res.get("success") is not True:
        raise RuntimeError("Meta did not confirm the status update. Refresh the campaign before retrying.")
    # This write has no campaign ID; invalidate the connection's bounded
    # detail cache so both configured and effective statuses are refreshed.
    invalidate_campaign_detail_cache()
    return res


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def campaign_daily_insights(campaign_id: str, days: int = 6, tz: str | None = None) -> list[dict]:
    """Return daily insights for a campaign over the last N days (inclusive of today) in the provided timezone."""
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    try:
        n = max(1, min(int(days or 6), 30))
    except Exception:
        n = 6
    # Compute bounds in caller timezone to avoid off-by-one after midnight
    today = _today_in_tz(tz)
    until = today
    since = until - timedelta(days=n-1)
    time_range = {"since": since.isoformat(), "until": until.isoformat()}
    params = {
        "level": "campaign",
        "time_increment": 1,
        "fields": "spend,actions,ctr,cpp,impressions,clicks",
        "time_range": json.dumps(time_range),
        "limit": 250,
    }
    res = _get(f"{campaign_id}/insights", params)
    rows = (res or {}).get("data") or []
    out: list[dict] = []
    for r in rows:
        ds = (r or {}).get("date_start") or (r or {}).get("date_stop")
        spend = _parse_float((r or {}).get("spend")) or 0.0
        ctr = _parse_float((r or {}).get("ctr"))
        cpp = _parse_float((r or {}).get("cpp"))
        actions = (r or {}).get("actions") or []
        purchases = _action_count(actions, [
            "purchase",
            "omni_purchase",
            "onsite_conversion.purchase",
            "offsite_conversion.fb_pixel_purchase",
        ])
        add_to_cart = _action_count(actions, [
            "add_to_cart",
            "omni_add_to_cart",
            "onsite_conversion.add_to_cart",
            "offsite_conversion.fb_pixel_add_to_cart",
        ])
        out.append({
            "date": ds,
            "spend": round(spend, 2),
            "purchases": int(purchases) if purchases is not None else 0,
            "cpp": round(cpp, 2) if cpp is not None else None,
            "ctr": round(ctr, 3) if ctr is not None else None,
            "add_to_cart": int(add_to_cart) if add_to_cart is not None else 0,
        })
    # Ensure days are sorted by date ascending
    try:
        out.sort(key=lambda x: x.get("date") or "")
    except Exception:
        pass
    return out


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def get_campaign_summary(campaign_id: str, *, since: str, until: str) -> dict:
    """Fetch a single campaign's summary for a date range.

    Returns:
      { campaign_id, name, status, spend, purchases, cpp, ctr, add_to_cart }
    """
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    cid = str(campaign_id or "").strip()
    if not cid:
        raise RuntimeError("Missing campaign_id.")
    # 1) Campaign metadata (name + status)
    meta = _get(f"{cid}", {"fields": "id,name,effective_status,configured_status"})
    name = (meta or {}).get("name")
    st = (meta or {}).get("effective_status") or (meta or {}).get("configured_status")
    # 2) Insights for the time range
    params = {
        "level": "campaign",
        "fields": "spend,actions,ctr,cpp",
        "time_range": json.dumps({"since": since, "until": until}),
        "limit": 10,
    }
    res = _get(f"{cid}/insights", params)
    rows = (res or {}).get("data") or []
    r = rows[0] if rows else {}
    spend = _parse_float((r or {}).get("spend")) or 0.0
    ctr = _parse_float((r or {}).get("ctr"))
    cpp = _parse_float((r or {}).get("cpp"))
    actions = (r or {}).get("actions") or []
    purchases = _action_count(actions, [
        "purchase",
        "omni_purchase",
        "onsite_conversion.purchase",
        "offsite_conversion.fb_pixel_purchase",
    ])
    add_to_cart = _action_count(actions, [
        "add_to_cart",
        "omni_add_to_cart",
        "onsite_conversion.add_to_cart",
        "offsite_conversion.fb_pixel_add_to_cart",
    ])
    eff_cpp = cpp if (cpp is not None and cpp >= 0) else (spend / purchases if purchases > 0 else None)
    return {
        "campaign_id": cid,
        "name": name,
        "status": str(st or "").upper() if st else None,
        "spend": round(spend, 2),
        "purchases": int(purchases) if purchases is not None else 0,
        "cpp": round(eff_cpp, 2) if eff_cpp is not None else None,
        "ctr": round(ctr, 3) if ctr is not None else None,
        "add_to_cart": int(add_to_cart) if add_to_cart is not None else 0,
    }


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def list_active_campaigns_with_insights(date_preset: str = "last_7d", ad_account_id: str | None = None, since: str | None = None, until: str | None = None, profit_only: bool = False) -> list[dict]:
    """Return campaigns (ACTIVE and PAUSED) with key insights for a recent window.

    Metrics per campaign:
      - name
      - spend
      - purchases
      - cpp (cost per purchase)
      - ctr
      - add_to_cart
      - status (effective)
    """
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    if not (ad_account_id or _default_account()):
        raise RuntimeError("Choose an ad account first.")
    acct = str(ad_account_id or _default_account())

    params: dict = {
        "level": "campaign",
        "fields": "campaign_id,campaign_name,spend" if profit_only else "campaign_id,campaign_name,spend,actions,ctr,cpp",
        "limit": 250,
    }
    # The regular dashboard is an operational view, so it only needs campaigns
    # that are currently active or paused. Profit mode is a financial view:
    # campaigns that were archived after spending in the selected range must
    # still be included or the product's Meta spend will be understated.
    if not profit_only:
        params["filtering"] = json.dumps([
            {"field": "campaign.effective_status", "operator": "IN", "value": ["ACTIVE", "PAUSED"]}
        ])
    # Prefer explicit time_range if provided
    if since and until:
        params["time_range"] = json.dumps({"since": since, "until": until})
    else:
        params["date_preset"] = date_preset or "last_7d"

    # Insights and campaign metadata are independent Meta reads. Fetch them in
    # parallel so page latency is the slower request, not the sum of both.
    cparams: dict = {
        "fields": "id,name,effective_status,configured_status" if profit_only else "id,name,effective_status,configured_status,created_time",
        "limit": 500,
    }
    if not profit_only:
        cparams["filtering"] = json.dumps([
            {"field": "effective_status", "operator": "IN", "value": ["ACTIVE", "PAUSED"]}
        ])
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as executor:
        # Both edges are paginated. Reading only their first page silently
        # dropped spend once an account had more than 250 campaign insight rows.
        insights_future = executor.submit(copy_context().run, _list_graph_edge_all, f"act_{acct}/insights", params)
        campaigns_future = executor.submit(copy_context().run, _list_graph_edge_all, f"act_{acct}/campaigns", cparams)
        rows = insights_future.result()
        # Current metadata supplies statuses, names and active zero-spend rows.
        # A failed read must not become a cached, apparently complete inventory.
        crows = campaigns_future.result()

    # Shape current statuses for these campaigns
    status_map: dict[str, str] = {}
    name_map: dict[str, str] = {}
    try:
        for c in (crows or []):
            cid = str((c or {}).get("id") or "")
            eff = (c or {}).get("effective_status") or (c or {}).get("configured_status")
            if cid:
                status_map[cid] = str(eff or "")
                if c.get("name"):
                    name_map[cid] = str(c["name"])
    except Exception:
        status_map = {}
    # Build created_time lookup from campaign metadata
    created_map: dict[str, str] = {}
    try:
        for c in (crows or []):
            cid = str((c or {}).get("id") or "")
            ct = (c or {}).get("created_time")
            if cid and ct:
                created_map[cid] = str(ct)
    except Exception:
        created_map = {}
    out: list[dict] = []
    seen_ids: set[str] = set()
    for r in rows:
        cid = (r or {}).get("campaign_id")
        name = name_map.get(str(cid)) or (r or {}).get("campaign_name")
        spend = _parse_float((r or {}).get("spend")) or 0.0
        if profit_only:
            ctr = None
            eff_cpp = None
            purchases = 0
            add_to_cart = 0
        else:
            ctr = _parse_float((r or {}).get("ctr"))
            cpp = _parse_float((r or {}).get("cpp"))
            actions = (r or {}).get("actions") or []
            purchases = _action_count(actions, [
                "purchase",
                "omni_purchase",
                "onsite_conversion.purchase",
                "offsite_conversion.fb_pixel_purchase",
            ])
            add_to_cart = _action_count(actions, [
                "add_to_cart",
                "omni_add_to_cart",
                "onsite_conversion.add_to_cart",
                "offsite_conversion.fb_pixel_add_to_cart",
            ])
            eff_cpp = cpp if (cpp is not None and cpp >= 0) else (spend / purchases if purchases > 0 else None)
        if cid:
            seen_ids.add(str(cid))
        out.append({
            "campaign_id": cid,
            "name": name,
            "spend": round(spend, 2),
            "purchases": int(purchases) if purchases is not None else 0,
            "cpp": round(eff_cpp, 2) if eff_cpp is not None else None,
            "ctr": round(ctr, 3) if ctr is not None else None,
            "add_to_cart": int(add_to_cart) if add_to_cart is not None else 0,
            "status": (status_map.get(str(cid)) or "").upper() if cid else None,
            "created_time": created_map.get(str(cid)) if cid else None,
        })
    # Meta's insights edge omits active campaigns that have no rows for the
    # selected date range. Add those campaigns back with zeroed metrics so
    # "analyze all active" really means all currently active campaigns.
    try:
        for c in (crows or []):
            cid = str((c or {}).get("id") or "")
            if not cid or cid in seen_ids:
                continue
            eff = str((c or {}).get("effective_status") or (c or {}).get("configured_status") or "").upper()
            if eff not in ("ACTIVE", "PAUSED"):
                continue
            out.append({
                "campaign_id": cid,
                "name": (c or {}).get("name"),
                "spend": 0.0,
                "purchases": 0,
                "cpp": None,
                "ctr": None,
                "add_to_cart": 0,
                "status": eff,
                "created_time": (c or {}).get("created_time"),
            })
    except Exception:
        pass
    return out


def _upload_image(url: str):
    res = _post(f"act_{AD_ACCOUNT_ID}/adimages", {"url": url})
    images = res.get("images", {})
    first = next(iter(images.values()))
    return first["hash"]

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def create_campaign_with_ads(payload: dict, angles: list, creatives: list, landing_url: str) -> dict:
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    if not AD_ACCOUNT_ID:
        raise RuntimeError("META_AD_ACCOUNT_ID is not set (numeric, without 'act_').")
    if not PAGE_ID:
        raise RuntimeError("META_PAGE_ID is not set.")
    # Build request log for tracing
    requests_log = []

    # Campaign
    # Preflight: verify ad account is accessible by the token
    _get(f"act_{AD_ACCOUNT_ID}", {"fields": "id,account_status,name"})
    campaign_payload = {
        "name": f"Test {payload.get('title','Product')}",
        "objective": "OUTCOME_TRAFFIC" if OBJECTIVE not in ("CONVERSIONS", "SALES") else "OUTCOME_SALES",
        "status": "PAUSED",
        "buying_type": "AUCTION",
        "special_ad_categories": ["NONE"]
    }
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/campaigns", "payload": campaign_payload})
    camp = _post(f"act_{AD_ACCOUNT_ID}/campaigns", campaign_payload)
    requests_log[-1]["response"] = camp

    results = {"campaign_id": camp["id"], "adsets": [], "requests": requests_log}

    # Determine daily budget (minor units). Default to $9.00 if not provided.
    try:
        budget_major = float(payload.get("adset_budget", 9)) if isinstance(payload, dict) else 9.0
    except Exception:
        budget_major = 9.0
    daily_budget_minor = max(100, int(round(budget_major * 100)))

    for a in angles:
        # Allow per-test targeting override via payload["targeting"]
        targeting_spec = payload.get("targeting") if isinstance(payload, dict) else None
        if not targeting_spec:
            targeting_spec = {"geo_locations": {"countries": COUNTRIES}}
        # Ensure it is JSON-encoded for the API
        targeting_json = json.dumps(targeting_spec) if not isinstance(targeting_spec, str) else targeting_spec
        adset_payload = {
            "name": f"{a['name']} AdSet",
            "campaign_id": camp["id"],
            "daily_budget": daily_budget_minor,
            "status": "PAUSED",
            "billing_event": "IMPRESSIONS",
            "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
            # For conversions/sales, use a valid optimization goal for pixel conversions
            "optimization_goal": "LINK_CLICKS" if OBJECTIVE not in ("CONVERSIONS", "SALES") else "OFFSITE_CONVERSIONS",
            # Meta Marketing API expects JSON-encoded targeting for form-encoded posts
            "targeting": targeting_json
        }
        if OBJECTIVE in ("CONVERSIONS", "SALES"):
            if not PIXEL_ID:
                raise RuntimeError("META_PIXEL_ID is required for conversions objective.")
            # JSON-encode promoted_object including a conversion event for SALES/CONVERSIONS
            adset_payload["promoted_object"] = json.dumps({"pixel_id": PIXEL_ID, "custom_event_type": "PURCHASE"})
        requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/adsets", "payload": adset_payload})
        adset = _post(f"act_{AD_ACCOUNT_ID}/adsets", adset_payload)
        requests_log[-1]["response"] = adset

        cr = next((c for c in creatives if c["angle"]["name"] == a["name"]), None)
        if not cr:
            continue

        image_hash = _upload_image(cr["image_url"])
        # We can't log upload payload fully (URL inside), but capture path
        requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/adimages", "payload": {"url": cr["image_url"]}, "response": {"image_hash": image_hash}})

        utm_link = campaign_landing_url(landing_url, camp["id"], "cpc", a["name"])

        story_spec = {
            "page_id": PAGE_ID,
            "link_data": {
                "image_hash": image_hash,
                "link": utm_link,
                "message": a["primaries"][0],
                "name": a["headlines"][0]
            }
        }

        creative_payload = {
            "name": f"{a['name']} Creative",
            "object_story_spec": json.dumps(story_spec),
            "url_tags": META_ID_TAGS,
        }
        requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/adcreatives", "payload": creative_payload})
        creative = _post(f"act_{AD_ACCOUNT_ID}/adcreatives", creative_payload)
        requests_log[-1]["response"] = creative

        ad_payload = {
            "name": f"{a['name']} Ad",
            "adset_id": adset["id"],
            "creative": json.dumps({"creative_id": creative["id"]}),
            "status": "PAUSED"
        }
        requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/ads", "payload": ad_payload})
        ad = _post(f"act_{AD_ACCOUNT_ID}/ads", ad_payload)
        requests_log[-1]["response"] = ad

        results["adsets"].append({
            "adset_id": adset["id"],
            "ad_id": ad["id"],
            "creative_id": creative["id"],
        })

    return results


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def create_draft_image_campaign(ad: dict) -> dict:
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    if not AD_ACCOUNT_ID:
        raise RuntimeError("META_AD_ACCOUNT_ID is not set (numeric, without 'act_').")
    if not PAGE_ID:
        raise RuntimeError("META_PAGE_ID is not set.")

    requests_log = []

    # Preflight: verify ad account is accessible by the token
    _get(f"act_{AD_ACCOUNT_ID}", {"fields": "id,account_status,name"})

    campaign_payload = {
        "name": ad.get("campaign_name") or f"Test {ad.get('title','Product')}",
        "objective": "OUTCOME_TRAFFIC" if OBJECTIVE not in ("CONVERSIONS", "SALES") else "OUTCOME_SALES",
        "status": "PAUSED",
        "buying_type": "AUCTION",
        "special_ad_categories": ["NONE"],
    }
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/campaigns", "payload": campaign_payload})
    camp = _post(f"act_{AD_ACCOUNT_ID}/campaigns", campaign_payload)
    requests_log[-1]["response"] = camp

    results = {"campaign_id": camp["id"], "adsets": [], "requests": requests_log}

    # Budget
    try:
        budget_major = float(ad.get("adset_budget", 9))
    except Exception:
        budget_major = 9.0
    daily_budget_minor = max(100, int(round(budget_major * 100)))

    # Targeting: allow saved audience or explicit geo
    targeting_spec = ad.get("targeting")
    saved_audience_id = ad.get("saved_audience_id")
    if saved_audience_id and not targeting_spec:
        targeting_spec = {"saved_audience_id": saved_audience_id}
    if not targeting_spec:
        targeting_spec = {"geo_locations": {"countries": COUNTRIES}}
    targeting_json = json.dumps(targeting_spec) if not isinstance(targeting_spec, str) else targeting_spec

    adset_payload = {
        "name": ad.get("adset_name") or "Image AdSet",
        "campaign_id": camp["id"],
        "daily_budget": daily_budget_minor,
        "status": "PAUSED",
        "billing_event": "IMPRESSIONS",
        "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
        "optimization_goal": "LINK_CLICKS" if OBJECTIVE not in ("CONVERSIONS", "SALES") else "OFFSITE_CONVERSIONS",
        "targeting": targeting_json,
    }
    if OBJECTIVE in ("CONVERSIONS", "SALES"):
        if not PIXEL_ID:
            raise RuntimeError("META_PIXEL_ID is required for conversions objective.")
        adset_payload["promoted_object"] = json.dumps({"pixel_id": PIXEL_ID, "custom_event_type": "PURCHASE"})
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/adsets", "payload": adset_payload})
    adset = _post(f"act_{AD_ACCOUNT_ID}/adsets", adset_payload)
    requests_log[-1]["response"] = adset

    image_url = ad.get("image_url")
    if not image_url:
        raise RuntimeError("image_url is required for image ad.")
    landing_url = ad.get("landing_url")
    if not landing_url:
        raise RuntimeError("landing_url is required.")

    image_hash = _upload_image(image_url)
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/adimages", "payload": {"url": image_url}, "response": {"image_hash": image_hash}})

    cta = (ad.get("call_to_action") or "SHOP_NOW").upper()
    primary_text = ad.get("primary_text") or ad.get("text") or ""
    headline = ad.get("headline") or ""
    description = ad.get("description") or ""

    story_spec = {
        "page_id": PAGE_ID,
        "link_data": {
            "image_hash": image_hash,
            "link": landing_url,
            "message": primary_text,
            "name": headline,
            "description": description,
            "call_to_action": {
                "type": cta,
                "value": {"link": landing_url},
            },
        },
    }

    creative_payload = {
        "name": ad.get("creative_name") or "Image Ad Creative",
        "url_tags": META_ID_TAGS,
        "object_story_spec": json.dumps(story_spec),
    }
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/adcreatives", "payload": creative_payload})
    creative = _post(f"act_{AD_ACCOUNT_ID}/adcreatives", creative_payload)
    requests_log[-1]["response"] = creative

    ad_payload = {
        "name": ad.get("ad_name") or "Image Ad",
        "adset_id": adset["id"],
        "creative": json.dumps({"creative_id": creative["id"]}),
        "status": "PAUSED",
    }
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/ads", "payload": ad_payload})
    ad_obj = _post(f"act_{AD_ACCOUNT_ID}/ads", ad_payload)
    requests_log[-1]["response"] = ad_obj

    results["adsets"].append({
        "adset_id": adset["id"],
        "ad_id": ad_obj["id"],
        "creative_id": creative["id"],
    })
    results["requests"] = requests_log
    return results


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def create_draft_carousel_campaign(ad: dict) -> dict:
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    if not AD_ACCOUNT_ID:
        raise RuntimeError("META_AD_ACCOUNT_ID is not set (numeric, without 'act_').")
    if not PAGE_ID:
        raise RuntimeError("META_PAGE_ID is not set.")

    requests_log: list[dict] = []

    # Preflight: verify ad account is accessible by the token
    _get(f"act_{AD_ACCOUNT_ID}", {"fields": "id,account_status,name"})

    campaign_payload = {
        "name": ad.get("campaign_name") or f"Test {ad.get('title','Product')}",
        "objective": "OUTCOME_TRAFFIC" if OBJECTIVE not in ("CONVERSIONS", "SALES") else "OUTCOME_SALES",
        "status": "PAUSED",
        "buying_type": "AUCTION",
        "special_ad_categories": ["NONE"],
    }
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/campaigns", "payload": campaign_payload})
    camp = _post(f"act_{AD_ACCOUNT_ID}/campaigns", campaign_payload)
    requests_log[-1]["response"] = camp

    results = {"campaign_id": camp["id"], "adsets": [], "requests": requests_log}

    # Budget
    try:
        budget_major = float(ad.get("adset_budget", 9))
    except Exception:
        budget_major = 9.0
    daily_budget_minor = max(100, int(round(budget_major * 100)))

    # Targeting: allow saved audience or explicit geo
    targeting_spec = ad.get("targeting")
    saved_audience_id = ad.get("saved_audience_id")
    if saved_audience_id and not targeting_spec:
        targeting_spec = {"saved_audience_id": saved_audience_id}
    if not targeting_spec:
        targeting_spec = {"geo_locations": {"countries": COUNTRIES}}
    targeting_json = json.dumps(targeting_spec) if not isinstance(targeting_spec, str) else targeting_spec

    adset_payload = {
        "name": ad.get("adset_name") or "Carousel AdSet",
        "campaign_id": camp["id"],
        "daily_budget": daily_budget_minor,
        "status": "PAUSED",
        "billing_event": "IMPRESSIONS",
        "bid_strategy": "LOWEST_COST_WITHOUT_CAP",
        "optimization_goal": "LINK_CLICKS" if OBJECTIVE not in ("CONVERSIONS", "SALES") else "OFFSITE_CONVERSIONS",
        "targeting": targeting_json,
    }
    if OBJECTIVE in ("CONVERSIONS", "SALES"):
        if not PIXEL_ID:
            raise RuntimeError("META_PIXEL_ID is required for conversions objective.")
        adset_payload["promoted_object"] = json.dumps({"pixel_id": PIXEL_ID, "custom_event_type": "PURCHASE"})
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/adsets", "payload": adset_payload})
    adset = _post(f"act_{AD_ACCOUNT_ID}/adsets", adset_payload)
    requests_log[-1]["response"] = adset

    cards = ad.get("cards") or []
    if not isinstance(cards, list) or len(cards) < 2:
        raise RuntimeError("Provide at least 2 cards for a carousel (cards: [{ image_url, headline?, description?, link?, call_to_action? }]).")

    landing_url = ad.get("landing_url")
    if not landing_url:
        raise RuntimeError("landing_url is required.")

    primary_text = ad.get("primary_text") or ad.get("text") or ""
    default_cta = (ad.get("call_to_action") or "SHOP_NOW").upper()

    child_attachments = []
    for idx, card in enumerate(cards):
        image_url = card.get("image_url") if isinstance(card, dict) else None
        if not image_url:
            raise RuntimeError(f"cards[{idx}].image_url is required")
        image_hash = _upload_image(image_url)
        requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/adimages", "payload": {"url": image_url}, "response": {"image_hash": image_hash}})

        headline = card.get("headline") or ad.get("headline") or ""
        description = card.get("description") or ad.get("description") or ""
        card_link = card.get("link") or landing_url
        cta_type = (card.get("call_to_action") or default_cta).upper()

        child_attachments.append({
            "image_hash": image_hash,
            "link": card_link,
            "name": headline,
            "description": description,
            "call_to_action": {"type": cta_type, "value": {"link": card_link}},
        })

    story_spec = {
        "page_id": PAGE_ID,
        "link_data": {
            "message": primary_text,
            "link": landing_url,
            "child_attachments": child_attachments,
            "multi_share_optimized": True,
        },
    }

    creative_payload = {
        "name": ad.get("creative_name") or "Carousel Ad Creative",
        "url_tags": META_ID_TAGS,
        "object_story_spec": json.dumps(story_spec),
    }
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/adcreatives", "payload": creative_payload})
    creative = _post(f"act_{AD_ACCOUNT_ID}/adcreatives", creative_payload)
    requests_log[-1]["response"] = creative

    ad_payload = {
        "name": ad.get("ad_name") or "Carousel Ad",
        "adset_id": adset["id"],
        "creative": json.dumps({"creative_id": creative["id"]}),
        "status": "PAUSED",
    }
    requests_log.append({"path": f"act_{AD_ACCOUNT_ID}/ads", "payload": ad_payload})
    ad_obj = _post(f"act_{AD_ACCOUNT_ID}/ads", ad_payload)
    requests_log[-1]["response"] = ad_obj

    results["adsets"].append({
        "adset_id": adset["id"],
        "ad_id": ad_obj["id"],
        "creative_id": creative["id"],
    })
    results["requests"] = requests_log
    return results


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def get_campaign_ad_creatives(campaign_id: str) -> list[dict]:
    """Fetch ad creatives (headlines, primary text, description, landing URL) for all ads in a campaign.

    Returns a list of dicts:
      [{ ad_id, ad_name, headline, primary_text, description, landing_url }]
    """
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    cid = str(campaign_id or "").strip()
    if not cid:
        return []

    # 1) List ads under campaign
    try:
        ads_res = _get(f"{cid}/ads", {"fields": "id,name,creative{id}", "limit": 50})
        ads_rows = (ads_res or {}).get("data") or []
    except Exception:
        ads_rows = []

    out: list[dict] = []
    for ad in (ads_rows or []):
        ad_id = str((ad or {}).get("id") or "")
        ad_name = (ad or {}).get("name") or ""
        creative = (ad or {}).get("creative") or {}
        creative_id = str(creative.get("id") or "")
        if not creative_id:
            out.append({"ad_id": ad_id, "ad_name": ad_name, "headline": "", "primary_text": "", "description": "", "landing_url": ""})
            continue

        # 2) Fetch creative details
        try:
            cr = _get(creative_id, {"fields": "name,object_story_spec,title,body,effective_object_story_id"})
        except Exception:
            cr = {}

        headline = ""
        primary_text = ""
        description = ""
        landing_url = ""

        # Extract from object_story_spec.link_data
        oss = (cr or {}).get("object_story_spec") or {}
        link_data = oss.get("link_data") or {}
        if link_data:
            headline = str(link_data.get("name") or link_data.get("title") or "").strip()
            primary_text = str(link_data.get("message") or "").strip()
            description = str(link_data.get("description") or "").strip()
            landing_url = str(link_data.get("link") or "").strip()

        # Fallback to top-level fields
        if not headline:
            headline = str((cr or {}).get("title") or "").strip()
        if not primary_text:
            primary_text = str((cr or {}).get("body") or "").strip()

        out.append({
            "ad_id": ad_id,
            "ad_name": ad_name,
            "headline": headline,
            "primary_text": primary_text,
            "description": description,
            "landing_url": landing_url,
        })

    return out


# -------- Ad Creative Media & In-App Playback Helpers --------

_IFRAME_SRC_RE = re.compile(r"<iframe[^>]+src=[\"']([^\"']+)[\"']", re.IGNORECASE)
_ALLOWED_FACEBOOK_IFRAME_HOSTS = {
    "www.facebook.com",
    "facebook.com",
    "m.facebook.com",
    "web.facebook.com",
}
_ALLOWED_FACEBOOK_IFRAME_PATH_PREFIXES = (
    "/ads/api/preview_iframe.php",
    "/plugins/video.php",
    "/plugins/post.php",
    "/video/embed",
)
_ALLOWED_AD_PREVIEW_FORMATS = (
    "MOBILE_FEED_STANDARD",
    "DESKTOP_FEED_STANDARD",
    "INSTAGRAM_STANDARD",
    "INSTAGRAM_REELS",
    "INSTAGRAM_STORY",
    "FACEBOOK_REELS_MOBILE",
)
_AD_MEDIA_CREATIVE_FIELDS = (
    "id,name,title,body,object_type,image_url,image_hash,thumbnail_url,video_id,"
    "object_story_id,effective_object_story_id,effective_instagram_media_id,"
    "object_story_spec,asset_feed_spec"
)
_AD_MEDIA_CREATIVE_FIELDS_LEAN = (
    "id,name,title,body,object_type,image_url,image_hash,thumbnail_url,video_id,"
    "effective_object_story_id,object_story_spec,asset_feed_spec"
)
_AD_STATUS_ORDER = {
    "ACTIVE": 0,
    "PAUSED": 1,
    "ADSET_PAUSED": 2,
    "CAMPAIGN_PAUSED": 2,
    "PENDING_REVIEW": 3,
    "IN_PROCESS": 3,
    "PREAPPROVED": 3,
    "WITH_ISSUES": 4,
    "DISAPPROVED": 4,
    "ARCHIVED": 5,
}


def _safe_http_url(url: str | None) -> str | None:
    text = str(url or "").strip()
    if not text:
        return None
    try:
        parsed = urlparse(text)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return text
    except Exception:
        return None
    return None


def _normalize_facebook_permalink(raw: str | None) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.startswith("/"):
        return f"https://www.facebook.com{text}"
    return _safe_http_url(text)


def _extract_safe_facebook_iframe_url(raw_html: str | None) -> str | None:
    text = str(raw_html or "").strip()
    if not text:
        return None
    match = _IFRAME_SRC_RE.search(text)
    if not match:
        return None
    candidate = html.unescape(match.group(1)).strip()
    try:
        parsed = urlparse(candidate)
    except Exception:
        return None
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _ALLOWED_FACEBOOK_IFRAME_HOSTS:
        return None
    if not any(parsed.path.startswith(prefix) for prefix in _ALLOWED_FACEBOOK_IFRAME_PATH_PREFIXES):
        return None
    return candidate


def _facebook_video_plugin_url(permalink_url: str | None) -> str | None:
    normalized = _normalize_facebook_permalink(permalink_url)
    if not normalized:
        return None
    try:
        parsed = urlparse(normalized)
    except Exception:
        return None
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_FACEBOOK_IFRAME_HOSTS:
        return None
    path_lower = (parsed.path or "").lower()
    if not any(marker in path_lower for marker in ("/videos/", "/watch", "/reel/", "/reels/")):
        return None
    return f"https://www.facebook.com/plugins/video.php?href={quote_plus(normalized)}&show_text=false"


def _best_video_thumbnail(video: dict | None) -> str | None:
    if not isinstance(video, dict):
        return None
    thumbs_raw = video.get("thumbnails")
    rows = thumbs_raw.get("data") if isinstance(thumbs_raw, dict) else thumbs_raw
    candidates: list[tuple[int, int, int, str]] = []
    if isinstance(rows, list):
        for item in rows:
            if not isinstance(item, dict):
                continue
            uri = _safe_http_url(item.get("uri"))
            if not uri:
                continue
            preferred = 1 if item.get("is_preferred") else 0
            width = int(item.get("width") or 0)
            height = int(item.get("height") or 0)
            candidates.append((preferred, width * height, width, uri))
    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][3]
    return _safe_http_url(video.get("picture"))


def _ad_status_rank(status: str | None) -> int:
    return _AD_STATUS_ORDER.get(str(status or "").upper(), 6)


def _extract_story_page_id(creative: dict | None) -> str | None:
    if not isinstance(creative, dict):
        return None
    story = creative.get("object_story_spec") if isinstance(creative.get("object_story_spec"), dict) else {}
    page_id = str(story.get("page_id") or "").strip()
    if page_id:
        return page_id
    for key in ("effective_object_story_id", "object_story_id"):
        raw = str(creative.get(key) or "").strip()
        if "_" in raw:
            prefix = raw.split("_", 1)[0].strip()
            if prefix.isdigit():
                return prefix
    return None


def _collect_creative_asset_refs(creative: dict | None) -> tuple[set[str], set[str], bool]:
    """Collect image hashes, video IDs, and whether a direct full-res image exists."""
    image_hashes: set[str] = set()
    video_ids: set[str] = set()
    has_direct_full_image = False
    if not isinstance(creative, dict):
        return image_hashes, video_ids, has_direct_full_image

    def _add_hash(val):
        h = str(val or "").strip()
        if h:
            image_hashes.add(h)

    def _add_video(val):
        v = str(val or "").strip()
        if v:
            video_ids.add(v)

    _add_hash(creative.get("image_hash"))
    _add_video(creative.get("video_id"))
    if _safe_http_url(creative.get("image_url")):
        has_direct_full_image = True

    story = creative.get("object_story_spec") if isinstance(creative.get("object_story_spec"), dict) else {}
    link_data = story.get("link_data") if isinstance(story.get("link_data"), dict) else {}
    video_data = story.get("video_data") if isinstance(story.get("video_data"), dict) else {}
    photo_data = story.get("photo_data") if isinstance(story.get("photo_data"), dict) else {}
    template_data = story.get("template_data") if isinstance(story.get("template_data"), dict) else {}

    _add_hash(link_data.get("image_hash"))
    if _safe_http_url(link_data.get("image_url") or link_data.get("picture")):
        has_direct_full_image = True

    _add_video(video_data.get("video_id"))
    _add_hash(video_data.get("image_hash"))
    if _safe_http_url(video_data.get("image_url")):
        has_direct_full_image = True

    _add_hash(photo_data.get("image_hash"))
    if _safe_http_url(photo_data.get("url")):
        has_direct_full_image = True

    for container in (link_data, template_data):
        children = container.get("child_attachments")
        if isinstance(children, list):
            for child in children:
                if not isinstance(child, dict):
                    continue
                _add_hash(child.get("image_hash"))
                _add_video(child.get("video_id"))
                if _safe_http_url(child.get("image_url") or child.get("picture")):
                    has_direct_full_image = True

    asset_feed = creative.get("asset_feed_spec") if isinstance(creative.get("asset_feed_spec"), dict) else {}
    if isinstance(asset_feed.get("images"), list):
        for item in asset_feed["images"]:
            if not isinstance(item, dict):
                continue
            _add_hash(item.get("hash"))
            if _safe_http_url(item.get("url")):
                has_direct_full_image = True
    if isinstance(asset_feed.get("videos"), list):
        for item in asset_feed["videos"]:
            if not isinstance(item, dict):
                continue
            _add_video(item.get("video_id"))
            _add_hash(item.get("thumbnail_hash"))

    return image_hashes, video_ids, has_direct_full_image


def _fetch_ad_images_map(account_id: str | None, image_hashes: list[str]) -> dict[str, str]:
    acct = str(account_id or AD_ACCOUNT_ID or "").strip().removeprefix("act_")
    hashes = [str(h or "").strip() for h in (image_hashes or []) if str(h or "").strip()]
    if not acct or not hashes:
        return {}
    unique_hashes = list(dict.fromkeys(hashes))
    out: dict[str, str] = {}
    for start in range(0, len(unique_hashes), 50):
        chunk = unique_hashes[start : start + 50]
        try:
            res = _get(
                f"act_{acct}/adimages",
                {"hashes": json.dumps(chunk), "fields": "hash,url,permalink_url,url_128", "limit": 100},
            )
            rows = (res or {}).get("data") or []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                h = str(row.get("hash") or "").strip()
                url = _safe_http_url(row.get("url") or row.get("permalink_url") or row.get("url_128"))
                if h and url:
                    out[h] = url
        except MetaRateLimitError:
            break
        except Exception:
            continue
    return out


def _fetch_page_access_token(page_id: str) -> str | None:
    pid = str(page_id or "").strip()
    if not pid:
        return None
    try:
        res = _get(pid, {"fields": "access_token"})
        token = str((res or {}).get("access_token") or "").strip()
        return token or None
    except Exception:
        return None


def _normalize_video_payload(video_id: str, raw: dict | None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    permalink = _normalize_facebook_permalink(raw.get("permalink_url"))
    embed_url = _extract_safe_facebook_iframe_url(raw.get("embed_html")) or _facebook_video_plugin_url(permalink)
    duration = _parse_float(raw.get("length"))
    return {
        "video_id": str(raw.get("id") or video_id),
        "video_url": _safe_http_url(raw.get("source")),
        "thumbnail_url": _best_video_thumbnail(raw),
        "duration": round(duration, 1) if duration is not None and duration >= 0 else None,
        "title": str(raw.get("title") or "").strip(),
        "description": str(raw.get("description") or "").strip(),
        "permalink_url": permalink,
        "embed_url": embed_url,
    }


def _fetch_single_video_info(video_id: str, *, page_token: str | None = None) -> dict | None:
    vid = str(video_id or "").strip()
    if not vid:
        return None
    field_variants = (
        "id,source,picture,length,title,description,permalink_url,embed_html,thumbnails{uri,width,height,is_preferred}",
        "id,source,picture,length,title,permalink_url,embed_html",
        "id,source,picture,length,permalink_url",
    )

    def _query(fields: str):
        return _get(vid, {"fields": fields})

    for fields in field_variants:
        try:
            if page_token:
                with meta_access_token_scope(page_token):
                    res = _query(fields)
            else:
                res = _query(fields)
            if isinstance(res, dict) and (res.get("id") or res.get("source") or res.get("picture") or res.get("thumbnails")):
                return _normalize_video_payload(vid, res)
        except MetaRateLimitError:
            break
        except Exception:
            continue
    return None


def _merge_video_info(base: dict | None, extra: dict | None) -> dict | None:
    if not base:
        return extra
    if not extra:
        return base
    merged = dict(base)
    for key in ("video_url", "thumbnail_url", "duration", "title", "description", "permalink_url", "embed_url"):
        if not merged.get(key) and extra.get(key):
            merged[key] = extra[key]
    return merged


def _fetch_video_details_map(video_ids: list[str], *, page_ids: list[str] | None = None) -> dict[str, dict]:
    unique_ids = list(dict.fromkeys(str(v or "").strip() for v in (video_ids or []) if str(v or "").strip()))[:40]
    if not unique_ids:
        return {}
    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(unique_ids))) as executor:
        futures = {
            vid: executor.submit(copy_context().run, _fetch_single_video_info, vid)
            for vid in unique_ids
        }
        for vid, fut in futures.items():
            try:
                info = fut.result()
                if info:
                    out[vid] = info
            except Exception:
                pass

    # If a video belongs to a Facebook Page, Meta often hides `source` unless
    # queried with that Page's access token. Attempt best-effort Page token upgrade.
    missing_source = [vid for vid in unique_ids if not (out.get(vid) or {}).get("video_url")]
    unique_pages = list(dict.fromkeys(str(p or "").strip() for p in (page_ids or []) if str(p or "").strip()))[:3]
    if missing_source and unique_pages:
        page_tokens: list[str] = []
        for pid in unique_pages:
            tok = _fetch_page_access_token(pid)
            if tok and tok not in page_tokens:
                page_tokens.append(tok)
        for tok in page_tokens:
            still_missing = [vid for vid in missing_source if not (out.get(vid) or {}).get("video_url")]
            if not still_missing:
                break
            with ThreadPoolExecutor(max_workers=min(4, len(still_missing))) as executor:
                futures = {
                    vid: executor.submit(copy_context().run, _fetch_single_video_info, vid, page_token=tok)
                    for vid in still_missing
                }
                for vid, fut in futures.items():
                    try:
                        extra = fut.result()
                        if extra:
                            out[vid] = _merge_video_info(out.get(vid), extra) or extra
                    except Exception:
                        pass
    return out


def _fetch_highres_creatives_map(creative_ids: list[str]) -> dict[str, dict]:
    unique_ids = list(dict.fromkeys(str(c or "").strip() for c in (creative_ids or []) if str(c or "").strip()))[:30]
    if not unique_ids:
        return {}

    def _load_one(cid: str) -> dict | None:
        for fields in (_AD_MEDIA_CREATIVE_FIELDS, _AD_MEDIA_CREATIVE_FIELDS_LEAN, "id,name,title,body,object_type,image_url,thumbnail_url,video_id"):
            try:
                res = _get(cid, {"fields": fields, "thumbnail_width": 720, "thumbnail_height": 720})
                if isinstance(res, dict) and res.get("id"):
                    return res
            except Exception:
                continue
        return None

    out: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(unique_ids))) as executor:
        futures = {cid: executor.submit(copy_context().run, _load_one, cid) for cid in unique_ids}
        for cid, fut in futures.items():
            try:
                res = fut.result()
                if res:
                    out[cid] = res
            except Exception:
                pass
    return out


def _fetch_story_media_hint(story_id: str, *, page_token: str | None = None) -> dict | None:
    sid = str(story_id or "").strip()
    if not sid:
        return None
    params = {"fields": "full_picture,permalink_url,attachments{media_type,media,target,url,title,description,subattachments}"}
    try:
        if page_token:
            with meta_access_token_scope(page_token):
                res = _get(sid, params)
        else:
            res = _get(sid, params)
    except Exception:
        return None
    if not isinstance(res, dict):
        return None

    hint: dict = {
        "image_url": _safe_http_url(res.get("full_picture")),
        "permalink_url": _normalize_facebook_permalink(res.get("permalink_url")),
        "video_id": None,
        "carousel_items": [],
    }
    attachments = ((res.get("attachments") or {}).get("data") if isinstance(res.get("attachments"), dict) else None) or []
    for att in attachments:
        if not isinstance(att, dict):
            continue
        mtype = str(att.get("media_type") or "").lower()
        target = att.get("target") if isinstance(att.get("target"), dict) else {}
        media = att.get("media") if isinstance(att.get("media"), dict) else {}
        media_img = (media.get("image") or {}).get("src") if isinstance(media.get("image"), dict) else None
        if not hint["image_url"]:
            hint["image_url"] = _safe_http_url(media_img)
        if mtype == "video" and target.get("id") and not hint["video_id"]:
            hint["video_id"] = str(target.get("id")).strip()
        sub = ((att.get("subattachments") or {}).get("data") if isinstance(att.get("subattachments"), dict) else None) or []
        if len(sub) >= 2:
            cards: list[dict] = []
            for idx, item in enumerate(sub):
                if not isinstance(item, dict):
                    continue
                sub_media = item.get("media") if isinstance(item.get("media"), dict) else {}
                sub_img = _safe_http_url((sub_media.get("image") or {}).get("src") if isinstance(sub_media.get("image"), dict) else None)
                sub_target = item.get("target") if isinstance(item.get("target"), dict) else {}
                sub_type = str(item.get("media_type") or "").lower()
                sub_vid = str(sub_target.get("id") or "").strip() if sub_type == "video" else ""
                if sub_img or sub_vid:
                    cards.append({
                        "index": idx,
                        "media_type": "video" if sub_vid else "image",
                        "image_url": sub_img,
                        "thumbnail_url": sub_img,
                        "video_id": sub_vid or None,
                        "headline": str(item.get("title") or "").strip(),
                        "description": str(item.get("description") or "").strip(),
                        "link": _safe_http_url(item.get("url")) or "",
                    })
            if len(cards) >= 2:
                hint["carousel_items"] = cards
    return hint


def _first_asset_feed_text(items) -> str:
    if not isinstance(items, list):
        return ""
    for item in items:
        if isinstance(item, dict):
            text = str(item.get("text") or "").strip()
            if text:
                return text
        elif isinstance(item, str) and item.strip():
            return item.strip()
    return ""


def _build_ad_media_item(
    ad: dict,
    *,
    image_url_by_hash: dict[str, str],
    video_by_id: dict[str, dict],
    story_hints: dict[str, dict] | None = None,
) -> dict:
    ad = ad if isinstance(ad, dict) else {}
    creative = ad.get("creative") if isinstance(ad.get("creative"), dict) else {}
    story = creative.get("object_story_spec") if isinstance(creative.get("object_story_spec"), dict) else {}
    link_data = story.get("link_data") if isinstance(story.get("link_data"), dict) else {}
    video_data = story.get("video_data") if isinstance(story.get("video_data"), dict) else {}
    photo_data = story.get("photo_data") if isinstance(story.get("photo_data"), dict) else {}
    template_data = story.get("template_data") if isinstance(story.get("template_data"), dict) else {}
    asset_feed = creative.get("asset_feed_spec") if isinstance(creative.get("asset_feed_spec"), dict) else {}
    story_id = str(creative.get("effective_object_story_id") or creative.get("object_story_id") or "").strip()
    story_hint = (story_hints or {}).get(story_id) or {}

    def _resolve_hash(h: str | None) -> str | None:
        key = str(h or "").strip()
        return image_url_by_hash.get(key) if key else None

    ad_id = str(ad.get("id") or "").strip()
    adset_id = str(ad.get("adset_id") or "").strip()
    account_id = str(ad.get("account_id") or "").strip().removeprefix("act_")
    status = str(ad.get("effective_status") or ad.get("configured_status") or ad.get("status") or "").upper()
    creative_id = str(creative.get("id") or "").strip()
    object_type = str(creative.get("object_type") or "").upper()
    page_id = _extract_story_page_id(creative)
    preview_shareable_link = _safe_http_url(ad.get("preview_shareable_link"))

    creative_thumbnail = _safe_http_url(creative.get("thumbnail_url"))
    creative_image = _resolve_hash(creative.get("image_hash")) or _safe_http_url(creative.get("image_url"))

    # Copy fields
    cta_obj = (
        (video_data.get("call_to_action") if isinstance(video_data.get("call_to_action"), dict) else None)
        or (link_data.get("call_to_action") if isinstance(link_data.get("call_to_action"), dict) else None)
        or (template_data.get("call_to_action") if isinstance(template_data.get("call_to_action"), dict) else None)
        or {}
    )
    cta_type = str(cta_obj.get("type") or "").strip()
    if not cta_type and isinstance(asset_feed.get("call_to_action_types"), list) and asset_feed["call_to_action_types"]:
        cta_type = str(asset_feed["call_to_action_types"][0] or "").strip()

    headline = (
        str(video_data.get("title") or "").strip()
        or str(link_data.get("name") or link_data.get("title") or "").strip()
        or str(template_data.get("name") or "").strip()
        or _first_asset_feed_text(asset_feed.get("titles"))
        or str(creative.get("title") or "").strip()
    )
    primary_text = (
        str(video_data.get("message") or "").strip()
        or str(link_data.get("message") or "").strip()
        or str(photo_data.get("caption") or "").strip()
        or str(template_data.get("message") or "").strip()
        or _first_asset_feed_text(asset_feed.get("bodies"))
        or str(creative.get("body") or "").strip()
    )
    description = (
        str(video_data.get("link_description") or "").strip()
        or str(link_data.get("description") or "").strip()
        or str(template_data.get("description") or "").strip()
        or _first_asset_feed_text(asset_feed.get("descriptions"))
    )
    cta_link = (cta_obj.get("value") or {}).get("link") if isinstance(cta_obj.get("value"), dict) else None
    asset_link = None
    if isinstance(asset_feed.get("link_urls"), list):
        for item in asset_feed["link_urls"]:
            if isinstance(item, dict) and item.get("website_url"):
                asset_link = item.get("website_url")
                break
    landing_url = _safe_http_url(
        cta_link or link_data.get("link") or template_data.get("link") or asset_link
    ) or ""

    # 1) Carousel cards (link_data / template_data child_attachments)
    carousel_items: list[dict] = []
    raw_children = link_data.get("child_attachments") or template_data.get("child_attachments") or []
    if isinstance(raw_children, list) and len(raw_children) >= 2:
        for idx, child in enumerate(raw_children):
            if not isinstance(child, dict):
                continue
            c_vid = str(child.get("video_id") or "").strip()
            c_vinfo = video_by_id.get(c_vid) if c_vid else None
            c_img = (
                _resolve_hash(child.get("image_hash"))
                or _safe_http_url(child.get("image_url") or child.get("picture"))
            )
            c_thumb = c_img or (c_vinfo or {}).get("thumbnail_url") or creative_thumbnail
            c_type = "video" if c_vid else "image"
            if not (c_thumb or c_vid or c_img):
                continue
            carousel_items.append({
                "index": idx,
                "media_type": c_type,
                "thumbnail_url": c_thumb,
                "image_url": c_img if c_type == "image" else (c_img or (c_vinfo or {}).get("thumbnail_url")),
                "video_id": c_vid or None,
                "video_url": (c_vinfo or {}).get("video_url"),
                "video_duration": (c_vinfo or {}).get("duration"),
                "embed_url": (c_vinfo or {}).get("embed_url"),
                "permalink_url": (c_vinfo or {}).get("permalink_url"),
                "headline": str(child.get("name") or "").strip(),
                "description": str(child.get("description") or "").strip(),
                "link": _safe_http_url(child.get("link")) or landing_url,
            })

    # 2) Multi-asset dynamic / Advantage+ creatives (asset_feed_spec)
    feed_assets: list[dict] = []
    if not carousel_items and asset_feed:
        seen_vids: set[str] = set()
        for item in (asset_feed.get("videos") or []):
            if not isinstance(item, dict):
                continue
            vid = str(item.get("video_id") or "").strip()
            if not vid or vid in seen_vids:
                continue
            seen_vids.add(vid)
            vinfo = video_by_id.get(vid) or {}
            thumb = (
                _resolve_hash(item.get("thumbnail_hash"))
                or _safe_http_url(item.get("thumbnail_url"))
                or vinfo.get("thumbnail_url")
                or creative_thumbnail
            )
            feed_assets.append({
                "index": len(feed_assets),
                "media_type": "video",
                "thumbnail_url": thumb,
                "image_url": thumb,
                "video_id": vid,
                "video_url": vinfo.get("video_url"),
                "video_duration": vinfo.get("duration"),
                "embed_url": vinfo.get("embed_url"),
                "permalink_url": vinfo.get("permalink_url"),
                "headline": headline,
                "description": description,
                "link": landing_url,
            })
        seen_imgs: set[str] = set()
        for item in (asset_feed.get("images") or []):
            if not isinstance(item, dict):
                continue
            img_url = _resolve_hash(item.get("hash")) or _safe_http_url(item.get("url"))
            if not img_url or img_url in seen_imgs:
                continue
            seen_imgs.add(img_url)
            feed_assets.append({
                "index": len(feed_assets),
                "media_type": "image",
                "thumbnail_url": img_url,
                "image_url": img_url,
                "video_id": None,
                "video_url": None,
                "video_duration": None,
                "embed_url": None,
                "permalink_url": None,
                "headline": headline,
                "description": description,
                "link": landing_url,
            })
        if len(feed_assets) >= 2:
            carousel_items = feed_assets

    # 3) Boosted story carousel fallback
    if not carousel_items and story_hint.get("carousel_items"):
        for idx, card in enumerate(story_hint["carousel_items"]):
            c_vid = str(card.get("video_id") or "").strip()
            c_vinfo = video_by_id.get(c_vid) if c_vid else None
            c_img = _safe_http_url(card.get("image_url"))
            carousel_items.append({
                "index": idx,
                "media_type": "video" if c_vid else "image",
                "thumbnail_url": c_img or (c_vinfo or {}).get("thumbnail_url") or creative_thumbnail,
                "image_url": c_img,
                "video_id": c_vid or None,
                "video_url": (c_vinfo or {}).get("video_url"),
                "video_duration": (c_vinfo or {}).get("duration"),
                "embed_url": (c_vinfo or {}).get("embed_url"),
                "permalink_url": (c_vinfo or {}).get("permalink_url"),
                "headline": str(card.get("headline") or "").strip(),
                "description": str(card.get("description") or "").strip(),
                "link": str(card.get("link") or "") or landing_url,
            })

    # Primary video / image resolution
    primary_video_id = (
        str(video_data.get("video_id") or "").strip()
        or str(creative.get("video_id") or "").strip()
        or (feed_assets[0]["video_id"] if len(feed_assets) == 1 and feed_assets[0].get("video_id") else "")
        or str(story_hint.get("video_id") or "").strip()
        or None
    )
    vinfo = video_by_id.get(primary_video_id) if primary_video_id else None

    primary_image_url = (
        _resolve_hash(video_data.get("image_hash"))
        or _safe_http_url(video_data.get("image_url"))
        or _resolve_hash(link_data.get("image_hash"))
        or _safe_http_url(link_data.get("image_url") or link_data.get("picture"))
        or _resolve_hash(photo_data.get("image_hash"))
        or _safe_http_url(photo_data.get("url"))
        or creative_image
        or (feed_assets[0]["image_url"] if len(feed_assets) == 1 and feed_assets[0].get("image_url") else None)
        or _safe_http_url(story_hint.get("image_url"))
    )

    if carousel_items:
        media_type = "carousel"
        first_card = carousel_items[0]
        thumbnail_url = first_card.get("thumbnail_url") or primary_image_url or creative_thumbnail
        image_url = first_card.get("image_url") or primary_image_url or thumbnail_url
        first_video_card = next((c for c in carousel_items if c.get("media_type") == "video"), None)
        video_id = primary_video_id or (first_video_card.get("video_id") if first_video_card else None)
        video_url = (vinfo or {}).get("video_url") or (first_video_card.get("video_url") if first_video_card else None)
        video_duration = (vinfo or {}).get("duration") or (first_video_card.get("video_duration") if first_video_card else None)
        embed_url = (vinfo or {}).get("embed_url") or (first_video_card.get("embed_url") if first_video_card else None)
        permalink_url = (
            (vinfo or {}).get("permalink_url")
            or (first_video_card.get("permalink_url") if first_video_card else None)
            or story_hint.get("permalink_url")
        )
    elif primary_video_id or object_type == "VIDEO":
        media_type = "video"
        video_id = primary_video_id
        video_url = (vinfo or {}).get("video_url")
        video_duration = (vinfo or {}).get("duration")
        embed_url = (vinfo or {}).get("embed_url")
        permalink_url = (vinfo or {}).get("permalink_url") or story_hint.get("permalink_url")
        thumbnail_url = (
            _resolve_hash(video_data.get("image_hash"))
            or _safe_http_url(video_data.get("image_url"))
            or (vinfo or {}).get("thumbnail_url")
            or creative_thumbnail
            or primary_image_url
        )
        image_url = thumbnail_url
        if not headline and (vinfo or {}).get("title"):
            headline = str((vinfo or {}).get("title") or "").strip()
    elif primary_image_url or creative_thumbnail:
        media_type = "image"
        video_id = None
        video_url = None
        video_duration = None
        embed_url = None
        permalink_url = story_hint.get("permalink_url")
        image_url = primary_image_url or creative_thumbnail
        thumbnail_url = image_url or creative_thumbnail
    else:
        media_type = "unknown"
        video_id = None
        video_url = None
        video_duration = None
        embed_url = None
        permalink_url = story_hint.get("permalink_url")
        image_url = None
        thumbnail_url = None

    return {
        "ad_id": ad_id,
        "adset_id": adset_id,
        "account_id": account_id or None,
        "name": str(ad.get("name") or "").strip() or f"Ad {ad_id}",
        "status": status or None,
        "creative_id": creative_id or None,
        "media_type": media_type,
        "thumbnail_url": thumbnail_url,
        "image_url": image_url,
        "video_id": video_id,
        "video_url": video_url,
        "video_duration": video_duration,
        "embed_url": embed_url,
        "permalink_url": permalink_url,
        "preview_shareable_link": preview_shareable_link,
        "headline": headline,
        "primary_text": primary_text,
        "description": description,
        "cta_type": cta_type,
        "landing_url": landing_url,
        "page_id": page_id,
        "carousel_items": carousel_items,
    }


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, max=16), retry=retry_if_exception(_retryable_status_error), reraise=True)
def list_campaign_ads_media(campaign_id: str, *, ad_account_id: str | None = None) -> dict[str, list[dict]]:
    """Fetch all non-deleted ads in a campaign with resolved image/video media, grouped by adset_id."""
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    cid = str(campaign_id or "").strip()
    if not cid:
        return {}

    field_candidates = (
        f"id,name,adset_id,account_id,effective_status,configured_status,status,preview_shareable_link,creative{{{_AD_MEDIA_CREATIVE_FIELDS}}}",
        f"id,name,adset_id,account_id,effective_status,configured_status,status,creative{{{_AD_MEDIA_CREATIVE_FIELDS_LEAN}}}",
        "id,name,adset_id,account_id,effective_status,status,creative{id,name,title,body,object_type,image_url,image_hash,thumbnail_url,video_id,object_story_spec}",
    )
    raw_ads: list[dict] = []
    last_err: Exception | None = None
    for fields in field_candidates:
        try:
            raw_ads = _list_graph_edge_all(f"{cid}/ads", {"fields": fields, "limit": 100}, max_pages=5)
            last_err = None
            break
        except MetaRateLimitError:
            raise
        except Exception as exc:
            last_err = exc
    if last_err is not None:
        raise last_err

    # Exclude deleted ads, keep active/paused/campaign_paused/adset_paused/etc.
    ads: list[dict] = []
    for row in raw_ads:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        eff = str(row.get("effective_status") or "").upper()
        cfg = str(row.get("configured_status") or "").upper()
        if eff == "DELETED" or cfg == "DELETED":
            continue
        ads.append(row)

    if not ads:
        return {}

    # Stage A: expand any creatives that came back with only an ID
    bare_creative_ids: list[str] = []
    for ad in ads:
        cr = ad.get("creative") if isinstance(ad.get("creative"), dict) else {}
        cr_id = str(cr.get("id") or "").strip()
        if cr_id and not any(
            cr.get(k) for k in ("object_story_spec", "asset_feed_spec", "image_url", "thumbnail_url", "video_id", "image_hash")
        ):
            bare_creative_ids.append(cr_id)
    if bare_creative_ids:
        expanded = _fetch_highres_creatives_map(bare_creative_ids)
        for ad in ads:
            cr = ad.get("creative") if isinstance(ad.get("creative"), dict) else {}
            cr_id = str(cr.get("id") or "").strip()
            if cr_id in expanded:
                ad["creative"] = {**cr, **expanded[cr_id]}

    # Collect all hashes, video IDs, page IDs, low-res creatives, and story fallbacks
    image_hashes: set[str] = set()
    video_ids: set[str] = set()
    page_ids: list[str] = []
    lowres_creative_ids: list[str] = []
    story_ids_to_probe: list[str] = []
    resolved_account_id = str(ad_account_id or "").strip().removeprefix("act_")

    for ad in ads:
        if not resolved_account_id and ad.get("account_id"):
            resolved_account_id = str(ad.get("account_id")).strip().removeprefix("act_")
        cr = ad.get("creative") if isinstance(ad.get("creative"), dict) else {}
        cr_id = str(cr.get("id") or "").strip()
        hashes, vids, has_direct_img = _collect_creative_asset_refs(cr)
        image_hashes.update(hashes)
        video_ids.update(vids)
        pid = _extract_story_page_id(cr)
        if pid:
            page_ids.append(pid)
        if cr_id and cr_id not in bare_creative_ids and not hashes and not has_direct_img:
            lowres_creative_ids.append(cr_id)
        story_id = str(cr.get("effective_object_story_id") or cr.get("object_story_id") or "").strip()
        if story_id and not cr.get("object_story_spec") and not cr.get("asset_feed_spec") and not vids:
            story_ids_to_probe.append(story_id)

    # Stage B: resolve images, videos, high-res thumbnails, and boosted story hints in parallel
    image_url_by_hash: dict[str, str] = {}
    video_by_id: dict[str, dict] = {}
    highres_creatives: dict[str, dict] = {}
    story_hints: dict[str, dict] = {}

    with ThreadPoolExecutor(max_workers=4) as executor:
        img_fut = executor.submit(copy_context().run, _fetch_ad_images_map, resolved_account_id, sorted(image_hashes)) if image_hashes else None
        vid_fut = executor.submit(copy_context().run, _fetch_video_details_map, sorted(video_ids), page_ids=page_ids) if video_ids else None
        cr_fut = executor.submit(copy_context().run, _fetch_highres_creatives_map, lowres_creative_ids) if lowres_creative_ids else None
        story_futs = {
            sid: executor.submit(copy_context().run, _fetch_story_media_hint, sid)
            for sid in list(dict.fromkeys(story_ids_to_probe))[:10]
        }

        if img_fut:
            try:
                image_url_by_hash = img_fut.result() or {}
            except Exception:
                image_url_by_hash = {}
        if vid_fut:
            try:
                video_by_id = vid_fut.result() or {}
            except Exception:
                video_by_id = {}
        if cr_fut:
            try:
                highres_creatives = cr_fut.result() or {}
            except Exception:
                highres_creatives = {}
        for sid, fut in story_futs.items():
            try:
                hint = fut.result()
                if hint:
                    story_hints[sid] = hint
            except Exception:
                pass

    # Merge any upgraded high-res creatives (and resolve any newly discovered hashes/videos)
    extra_hashes: set[str] = set()
    extra_vids: set[str] = set()
    for ad in ads:
        cr = ad.get("creative") if isinstance(ad.get("creative"), dict) else {}
        cr_id = str(cr.get("id") or "").strip()
        if cr_id in highres_creatives:
            merged_cr = {**cr, **highres_creatives[cr_id]}
            ad["creative"] = merged_cr
            h_set, v_set, _ = _collect_creative_asset_refs(merged_cr)
            extra_hashes.update(h_set - set(image_url_by_hash.keys()))
            extra_vids.update(v_set - set(video_by_id.keys()))
    for hint in story_hints.values():
        if hint.get("video_id") and hint["video_id"] not in video_by_id:
            extra_vids.add(str(hint["video_id"]))
        for card in (hint.get("carousel_items") or []):
            if card.get("video_id") and card["video_id"] not in video_by_id:
                extra_vids.add(str(card["video_id"]))

    if extra_hashes:
        image_url_by_hash.update(_fetch_ad_images_map(resolved_account_id, sorted(extra_hashes)))
    if extra_vids:
        video_by_id.update(_fetch_video_details_map(sorted(extra_vids), page_ids=page_ids))

    # Group by adset_id and sort cleanly (ACTIVE first)
    grouped: dict[str, list[dict]] = {}
    for ad in ads:
        item = _build_ad_media_item(
            ad,
            image_url_by_hash=image_url_by_hash,
            video_by_id=video_by_id,
            story_hints=story_hints,
        )
        adset_key = item.get("adset_id") or "__unassigned__"
        grouped.setdefault(adset_key, []).append(item)

    for items in grouped.values():
        items.sort(key=lambda row: (_ad_status_rank(row.get("status")), str(row.get("name") or "").casefold(), str(row.get("ad_id") or "")))

    return grouped


def _fetch_ad_preview_iframe(ad_id: str, ad_format: str | None = None) -> tuple[str | None, str | None]:
    aid = str(ad_id or "").strip()
    if not aid:
        return None, None
    preferred = str(ad_format or "").strip().upper()
    formats: list[str] = []
    if preferred in _ALLOWED_AD_PREVIEW_FORMATS:
        formats.append(preferred)
    for fmt in ("MOBILE_FEED_STANDARD", "DESKTOP_FEED_STANDARD", "INSTAGRAM_STANDARD"):
        if fmt not in formats:
            formats.append(fmt)
    for fmt in formats:
        try:
            res = _get(f"{aid}/previews", {"ad_format": fmt})
            rows = (res or {}).get("data") or []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                iframe_url = _extract_safe_facebook_iframe_url(row.get("body"))
                if iframe_url:
                    return iframe_url, fmt
        except MetaRateLimitError:
            break
        except Exception:
            continue
    return None, None


def get_ad_media_playback(
    ad_id: str,
    *,
    video_id: str | None = None,
    page_id: str | None = None,
    ad_format: str | None = None,
) -> dict:
    """Resolve fresh playable video source and official Meta ad preview iframe for one ad."""
    if not _active_token():
        raise RuntimeError("META_ACCESS_TOKEN is not set.")
    aid = str(ad_id or "").strip()
    if not aid:
        raise RuntimeError("Missing ad_id.")

    vid = str(video_id or "").strip() or None
    pid = str(page_id or "").strip() or None
    shareable_link: str | None = None

    # Discover video_id / page_id / shareable preview link if needed
    try:
        ad_res = _get(
            aid,
            {
                "fields": (
                    "id,preview_shareable_link,"
                    "creative{id,video_id,object_story_id,effective_object_story_id,object_story_spec,asset_feed_spec}"
                )
            },
        )
        if isinstance(ad_res, dict):
            shareable_link = _safe_http_url(ad_res.get("preview_shareable_link"))
            cr = ad_res.get("creative") if isinstance(ad_res.get("creative"), dict) else {}
            if not pid:
                pid = _extract_story_page_id(cr)
            if not vid:
                _, vids, _ = _collect_creative_asset_refs(cr)
                if vids:
                    vid = next(iter(vids))
            if not vid:
                story_id = str(cr.get("effective_object_story_id") or cr.get("object_story_id") or "").strip()
                if story_id:
                    hint = _fetch_story_media_hint(story_id)
                    if hint and hint.get("video_id"):
                        vid = str(hint["video_id"])
    except Exception:
        pass

    video_info: dict | None = None
    preview_iframe_url: str | None = None
    used_format: str | None = None

    with ThreadPoolExecutor(max_workers=2) as executor:
        vid_fut = (
            executor.submit(
                copy_context().run,
                _fetch_video_details_map,
                [vid],
                page_ids=[pid] if pid else None,
            )
            if vid
            else None
        )
        prev_fut = executor.submit(copy_context().run, _fetch_ad_preview_iframe, aid, ad_format)

        if vid_fut:
            try:
                vmap = vid_fut.result() or {}
                video_info = vmap.get(vid)
            except Exception:
                video_info = None
        try:
            preview_iframe_url, used_format = prev_fut.result()
        except Exception:
            preview_iframe_url, used_format = None, None

    return {
        "ad_id": aid,
        "video_id": vid,
        "video_url": (video_info or {}).get("video_url"),
        "poster_url": (video_info or {}).get("thumbnail_url"),
        "duration": (video_info or {}).get("duration"),
        "preview_iframe_url": preview_iframe_url,
        "embed_url": (video_info or {}).get("embed_url"),
        "permalink_url": (video_info or {}).get("permalink_url"),
        "preview_shareable_link": shareable_link,
        "ad_format": used_format,
    }
