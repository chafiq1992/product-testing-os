"""Additional explicit dashboard operations with scoped reads and CAS writes.

The old product profit calculator scans default/all Meta accounts. It is never
called here. Campaign snapshots use its existing campaign calculator under the
selected account's token and preserve the dashboard's stated USD/MAD assumptions.
"""
from __future__ import annotations

import asyncio
import importlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app import db
from app.integrations import meta_client as meta
from . import storage, tools


@dataclass(frozen=True)
class _Record:
    value: Any
    raw: str | None
    exists: bool


def _setting(store: str, key: str) -> _Record:
    with db.SessionLocal() as session:
        row = session.execute(select(db.AppSetting.value).where(db.AppSetting.pk == db._mk_setting_pk(store, key))).first()
    if row is None:
        return _Record(None, None, False)
    try:
        value = json.loads(row[0]) if row[0] is not None else None
    except (TypeError, ValueError):
        raise tools.ToolError("The saved record is malformed. Review it in Ads Manager before changing it.") from None
    return _Record(value, row[0], True)


def _cas_setting(store: str, key: str, before: _Record, value: Any = None, *, remove: bool = False) -> bool:
    """The exact raw predicate also guards against writes from the normal UI."""
    table = db.AppSetting.__table__
    pk = db._mk_setting_pk(store, key)
    payload = json.dumps(value, ensure_ascii=False, allow_nan=False)
    try:
        with db.SessionLocal() as session:
            if before.exists:
                predicate = (table.c.pk == pk, table.c.value == before.raw)
                statement = delete(table).where(*predicate) if remove else update(table).where(*predicate).values(value=payload, updated_at=datetime.now(timezone.utc).replace(tzinfo=None))
                result = session.execute(statement)
                changed = result.rowcount == 1
            elif remove:
                changed = False
            else:
                session.execute(insert(table).values(pk=pk, store=store, key=key, value=payload, updated_at=datetime.now(timezone.utc).replace(tzinfo=None)))
                changed = True
            session.commit()
            return changed
    except IntegrityError:
        return False


def _expect(record: _Record, expected_hash: str) -> None:
    if tools.fingerprint(record.value) != expected_hash:
        raise tools.ToolError("The saved record changed. Read it again and review the latest state before retrying.")


async def _account_info(store: str, account: str) -> dict:
    value = await run_in_threadpool(tools._meta_call, store, account, meta._get, f"act_{account}", {"fields": "id,name,currency,timezone_name"})
    value = tools.unwrap(value)
    if not isinstance(value, dict):
        raise tools.ToolError("Meta did not return account metadata.")
    return value


class DailyPerformance(tools.Window):
    campaign_id: str = Field(pattern=r"^\d{1,30}$")


async def campaign_daily_performance(principal, args: DailyPerformance):
    tools.require_scope(principal, "ads:read")
    store = tools.require_store(principal, args.store)
    account = tools.require_account(principal, store, args.ad_account)
    campaign = await tools.entity(principal, store, account, args.campaign_id)
    info = await _account_info(store, account)
    params = {"level": "campaign", "time_increment": 1,
              "fields": "date_start,date_stop,spend,actions,ctr,cpp,impressions,clicks,reach,inline_link_clicks,inline_link_click_ctr,cpm,cpc",
              "time_range": json.dumps({"since": str(args.start), "until": str(args.end)}), "limit": 250}
    raw = await run_in_threadpool(tools._meta_call, store, account, meta._list_graph_edge_all, f"{args.campaign_id}/insights", params)
    if not isinstance(raw, list):
        raise tools.ToolError("Meta did not return daily performance rows.")
    days = []
    for row in raw:
        if not isinstance(row, dict):
            continue
        spend = meta._parse_float(row.get("spend"))
        purchases = meta._action_count(row.get("actions"), ["purchase", "omni_purchase", "onsite_conversion.purchase", "offsite_conversion.fb_pixel_purchase"])
        days.append({"date": row.get("date_start") or row.get("date_stop"), "spend": spend,
                     "meta_purchases": purchases, "meta_cost_per_purchase": spend / purchases if spend is not None and purchases > 0 else None,
                     "raw_meta": row})
    days.sort(key=lambda row: str(row.get("date") or ""))
    return {"campaign": campaign, "account": info, "currency": info.get("currency"),
            "range": {"start": str(args.start), "end": str(args.end), "timezone": info.get("timezone_name")},
            "days": days, "source": "Meta Marketing API daily insights", "fetched_at": datetime.now(timezone.utc).isoformat(),
            "limitations": ["Rows are only returned for days reported by Meta; a missing row is not zero delivery.",
                            "Purchases are Meta-reported, not confirmed, delivered or paid Shopify orders.",
                            "meta_cost_per_purchase is spend divided by purchases. raw_meta.cpp is retained as the distinct Meta CPP metric."]}


class ProductOrderSummary(tools.Store):
    product_ids: list[str] = Field(min_length=1, max_length=50)
    start: date
    end: date
    include_closed: bool = True

    @model_validator(mode="after")
    def valid_selection(self):
        if self.end < self.start or (self.end - self.start).days > 365:
            raise ValueError("Use an inclusive range of at most 366 days, start <= end.")
        if any(not value.isdigit() or len(value) > 30 for value in self.product_ids):
            raise ValueError("Product IDs must be numeric Shopify IDs.")
        self.product_ids = list(dict.fromkeys(self.product_ids))
        return self


async def product_order_summary(principal, args: ProductOrderSummary):
    tools.require_scope(principal, "ads:read")
    store = tools.require_store(principal, args.store)
    body = {"store": store, "names": args.product_ids, "start": str(args.start), "end": str(args.end),
            "include_closed": args.include_closed, "date_field": "processed"}
    totals, paid, delivery = await asyncio.gather(*[
        tools.backend_call(function, "OrdersCountRequest", body) for function in
        ("api_orders_count_by_title", "api_orders_count_paid_by_title", "api_orders_delivery_rate_by_title")])
    return {"store": store, "range": {"start": str(args.start), "end": str(args.end), "date_field": "Shopify processed_at"},
            "products": {pid: {"orders_total": totals.get(pid), "paid_orders_total": paid.get(pid), **delivery.get(pid, {})} for pid in args.product_ids},
            "source": "Existing Ads Manager Shopify order-summary services", "include_closed": args.include_closed,
            "limitations": ["Product-level orders are not attributed to a specific campaign or ad set.",
                            "Paid orders and fulfilled orders are different outcomes; paid_or_delivered follows the dashboard's paid/DELIVERED-tag rule.",
                            "Legacy order-count services can return zero after a provider fallback fails; verify surprising zero counts in the dashboard."]}


class CancelAnalysis(tools.Job):
    request_id: UUID


async def cancel_analysis(principal, args: CancelAnalysis):
    tools.require_scope(principal, "ads:analyze")
    store = tools.require_store(principal, args.store)
    job = storage.get(f"job:{args.job_id}")
    if not job or job.get("actor") != principal.subject or job.get("store") != store:
        raise tools.ToolError("Job not found for this connection.")
    tools.require_account(principal, store, job.get("account", ""))
    if job.get("kind") != "owner":
        raise tools.ToolError("The existing analyzer supports cancellation only for owner analysis jobs.")

    async def perform():
        from app.owner_analyzer import api_owner_analysis_cancel
        result = tools.unwrap(await api_owner_analysis_cancel(str(args.job_id), store=store))
        if not isinstance(result, dict) or result.get("cancel_requested") is not True:
            raise tools.ToolError("The analyzer did not confirm a cancellation request.")
        return {"job_id": str(args.job_id), "cancel_requested": True,
                "note": "Cancellation was requested; an in-progress provider call may finish. Poll analysis_status for the final state."}
    return await tools.once(principal, args.request_id, {"tool": "cancel_analysis", "store": store, "ad_account": job["account"], "job_id": str(args.job_id)}, perform)


class SnapshotRead(tools.Account):
    kind: Literal["campaign", "product"] = "campaign"
    target_id: str = Field(min_length=1, max_length=80)


def _snapshot_key(kind: str, account: str, target_id: str) -> str:
    if kind == "campaign":
        if not target_id.isdigit() or len(target_id) > 30:
            raise tools.ToolError("Campaign snapshots require a numeric campaign ID.")
        return db._profit_campaign_key(account, target_id)
    try:
        return "profit_card:" + str(UUID(target_id))
    except ValueError:
        raise tools.ToolError("Product snapshots require the saved profit card UUID.") from None


async def _validate_snapshot_scope(principal, store: str, account: str, kind: str, target_id: str, record: _Record):
    if kind == "campaign":
        await tools.entity(principal, store, account, target_id)
        return
    if not record.exists:
        return
    if not isinstance(record.value, dict) or not isinstance(record.value.get("campaigns", []), list):
        raise tools.ToolError("The saved product snapshot has an unknown campaign scope.")
    campaigns = record.value.get("campaigns", [])
    if len(campaigns) > 40:
        raise tools.ToolError("This all-account snapshot is too broad for a scoped connector read. Review it in Ads Manager.")
    for row in campaigns:
        cid = str(row.get("campaign_id", "")) if isinstance(row, dict) else ""
        verified = False
        for candidate in principal.stores[store]:
            try:
                await tools.entity(principal, store, candidate, cid)
                verified = True
                break
            except tools.ToolError:
                continue
        if not verified:
            raise tools.ToolError("This saved product snapshot includes campaigns that cannot all be verified within the current account grants.")


async def profit_snapshot(principal, args: SnapshotRead):
    tools.require_scope(principal, "ads:read")
    store = tools.require_store(principal, args.store)
    account = tools.require_account(principal, store, args.ad_account)
    key = _snapshot_key(args.kind, account, args.target_id)
    record = await run_in_threadpool(_setting, store, key)
    await _validate_snapshot_scope(principal, store, account, args.kind, args.target_id, record)
    return {"store": store, "kind": args.kind, "target_id": args.target_id, "snapshot": record.value,
            "expected_hash": tools.fingerprint(record.value), "exists": record.exists,
            "source": "Saved Ads Manager profit snapshot", "limitations": _PROFIT_LIMITATIONS}


_PROFIT_LIMITATIONS = ["These are the existing dashboard estimates, not a reconciled accounting statement.",
    "The calculator assumes Meta spend is USD and Shopify prices/cost inputs are MAD; currency checks are required before calculation.",
    "Product-level paid orders may support multiple campaigns; their revenue must not be summed across campaign snapshots.",
    "The legacy calculator uses best-effort Shopify reads; a zero product/order input can also reflect unavailable provider data.",
    "Product snapshot creation and refresh are unavailable here because the legacy product calculator reads default/all Meta accounts."]


class SnapshotChange(SnapshotRead):
    operation: Literal["create", "refresh", "delete"]
    expected_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_id: UUID
    start: date | None = None
    end: date | None = None

    @model_validator(mode="after")
    def valid_range(self):
        if (self.start is None) != (self.end is None):
            raise ValueError("Provide both start and end, or neither.")
        if self.start and self.end and (self.end < self.start or (self.end - self.start).days > 365):
            raise ValueError("Use an inclusive range of at most 366 days, start <= end.")
        return self


async def _compute_campaign_snapshot(store: str, account: str, campaign_id: str, start: str, end: str) -> dict:
    module = importlib.import_module("app.main")
    def compute():
        return module._compute_profit_campaign_card_sync(store=store, ad_account=account, campaign_id=campaign_id, start=start, end=end)
    result = await run_in_threadpool(tools._meta_call, store, account, compute)
    result = tools.unwrap(result)
    if not isinstance(result, dict) or str(result.get("campaign_id", "")) != campaign_id:
        raise tools.ToolError("The campaign calculator did not return the requested snapshot.")
    return result


async def change_profit_snapshot(principal, args: SnapshotChange):
    tools.require_scope(principal, "ads:write")
    tools.require_scope(principal, "ads:read")
    store = tools.require_store(principal, args.store)
    account = tools.require_account(principal, store, args.ad_account)
    if args.kind == "product" and args.operation != "delete":
        raise tools.ToolError("Product snapshot creation/refresh is unavailable: the existing product calculator scans default/all Meta accounts. Use campaign snapshots or the dashboard.")
    key = _snapshot_key(args.kind, account, args.target_id)

    async def perform():
        before = await run_in_threadpool(_setting, store, key)
        _expect(before, args.expected_hash)
        await _validate_snapshot_scope(principal, store, account, args.kind, args.target_id, before)
        if args.operation == "create" and before.exists:
            raise tools.ToolError("A snapshot already exists. Read it and request a refresh instead.")
        if args.operation in {"refresh", "delete"} and not before.exists:
            raise tools.ToolError("Saved snapshot not found.")
        if args.operation == "delete":
            saved = None
        else:
            info = await _account_info(store, account)
            if info.get("currency") != "USD":
                raise tools.ToolError("The existing profit calculator assumes USD Meta spend. This account's currency is not verified as USD.")
            previous = before.value if isinstance(before.value, dict) else {}
            previous_range = previous.get("range", {})
            start = str(args.start or previous_range.get("start") or "")
            end = str(args.end or previous_range.get("end") or "")
            if not start or not end:
                raise tools.ToolError("Snapshot calculation requires explicit start and end dates.")
            tools.Window(store=store, ad_account=account, start=start, end=end)
            snapshot = await _compute_campaign_snapshot(store, account, args.target_id, start, end)
            now = datetime.now(timezone.utc).isoformat()
            saved = {**previous, **snapshot, "ad_account": account, "campaign_id": args.target_id,
                     "created_at": previous.get("created_at") or now, "updated_at": now}
        changed = await run_in_threadpool(_cas_setting, store, key, before, saved, remove=args.operation == "delete")
        if not changed:
            raise tools.ToolError("The saved snapshot changed during the operation. No connector overwrite was applied; read and reconcile it.")
        return {"operation": args.operation, "kind": args.kind, "target_id": args.target_id, "snapshot": saved,
                "expected_hash": tools.fingerprint(saved), "deleted": args.operation == "delete", "limitations": _PROFIT_LIMITATIONS}
    return await tools.once(principal, args.request_id, {"tool": "change_profit_snapshot", **args.model_dump(mode="json"), "store": store, "ad_account": account}, perform)


class TimelineNotes(tools.Store):
    campaign_key: str = Field(min_length=1, max_length=200)
    offset: int = Field(default=0, ge=0, le=10000)
    limit: int = Field(default=50, ge=1, le=100)


async def timeline_notes(principal, args: TimelineNotes):
    tools.require_scope(principal, "ads:read")
    store = tools.require_store(principal, args.store)
    record = await run_in_threadpool(_setting, store, "campaign_meta:" + args.campaign_key)
    value = record.value if isinstance(record.value, dict) else {}
    notes = value.get("timeline", [])
    if not isinstance(notes, list):
        raise tools.ToolError("The saved timeline is malformed.")
    return {"store": store, "campaign_key": args.campaign_key, "expected_hash": tools.fingerprint(record.value),
            "notes": [{"index": index, "note": note, "note_fingerprint": tools.fingerprint(note)} for index, note in enumerate(notes) if args.offset <= index < args.offset + args.limit],
            "total": len(notes)}


class DeleteTimelineNote(tools.Store):
    campaign_key: str = Field(min_length=1, max_length=200)
    note_index: int = Field(ge=0, le=10000)
    note_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    request_id: UUID


async def delete_timeline_note(principal, args: DeleteTimelineNote):
    tools.require_scope(principal, "ads:write")
    tools.require_scope(principal, "ads:read")
    store = tools.require_store(principal, args.store)
    key = "campaign_meta:" + args.campaign_key

    async def perform():
        before = await run_in_threadpool(_setting, store, key)
        _expect(before, args.expected_hash)
        value = before.value if isinstance(before.value, dict) else {}
        notes = value.get("timeline", [])
        if not isinstance(notes, list) or args.note_index >= len(notes) or tools.fingerprint(notes[args.note_index]) != args.note_fingerprint:
            raise tools.ToolError("The exact timeline note no longer matches. Read the latest timeline before deleting.")
        removed = notes[args.note_index]
        saved = {**value, "timeline": [note for index, note in enumerate(notes) if index != args.note_index]}
        if not await run_in_threadpool(_cas_setting, store, key, before, saved):
            raise tools.ToolError("The timeline changed concurrently. No connector overwrite was applied; read it again.")
        return {"deleted": True, "campaign_key": args.campaign_key, "removed_note": removed,
                "remaining_notes": len(saved["timeline"]), "expected_hash": tools.fingerprint(saved)}
    return await tools.once(principal, args.request_id, {"tool": "delete_timeline_note", **args.model_dump(mode="json"), "store": store}, perform)


EXTRA_TOOLS = [
    tools.Tool("campaign_daily_performance", "Read verified campaign daily Meta metrics for exact inclusive dates, account timezone/currency, raw fields and computed cost per purchase.", DailyPerformance, campaign_daily_performance),
    tools.Tool("product_order_summary", "Read real Shopify product order totals, paid orders, fulfilment and paid/DELIVERED-tag rates for exact processed_at dates. Contains no customer records.", ProductOrderSummary, product_order_summary),
    tools.Tool("cancel_analysis", "Request cancellation of this admin's connector-started owner-analysis job only. Use the same request UUID on retries; poll for its final state.", CancelAnalysis, cancel_analysis, "ads:analyze", False, True),
    tools.Tool("profit_snapshot", "Read a saved campaign/product profit snapshot and exact expected_hash before a requested mutation. Verifies all included Meta campaign accounts.", SnapshotRead, profit_snapshot),
    tools.Tool("change_profit_snapshot", "Execute an explicitly requested campaign profit snapshot create/refresh/delete, or verified saved product snapshot delete. Requires expected_hash from a prior read and stable request UUID. Creation/refresh uses dashboard USD/MAD estimates. Does not change ads.", SnapshotChange, change_profit_snapshot, "ads:write", False, True),
    tools.Tool("timeline_notes", "Read paginated Product Life timeline notes with exact record hash, note index and fingerprint before deleting one requested note.", TimelineNotes, timeline_notes),
    tools.Tool("delete_timeline_note", "Delete exactly one user-requested timeline note using its read index, fingerprint, record expected_hash and stable request UUID. Atomic update preserves concurrent UI changes.", DeleteTimelineNote, delete_timeline_note, "ads:write", False, True),
]
