import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db
from app.ads_connector import advanced as extra, storage, tools
from app.ads_connector.auth import Principal


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "advanced.db"), connect_args={"check_same_thread": False})
    db.AppSetting.__table__.create(engine)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(storage, "_engine", lambda: engine)
    yield engine
    engine.dispose()


@pytest.fixture
def principal():
    return Principal("owner@example.test", {"irrakids": ("123",)}, frozenset({"ads:read", "ads:write", "ads:analyze"}), "test")


@pytest.fixture
def allowed_entity(monkeypatch):
    calls = []
    async def entity(principal, store, account, entity_id, kind="campaign"):
        tools.require_account(principal, store, account)
        calls.append((store, account, entity_id))
        if entity_id == "999":
            raise tools.ToolError("Wrong account")
        return {"id": entity_id, "name": "Product", "account_id": account}
    monkeypatch.setattr(tools, "entity", entity)
    return calls


@pytest.mark.asyncio
async def test_daily_performance_uses_exact_dates_and_computed_purchase_cpp(principal, allowed_entity, monkeypatch):
    calls = []
    def meta_call(store, account, fn, path, params):
        calls.append((store, account, fn, path, params))
        if path == "act_123":
            return {"id": path, "currency": "USD", "timezone_name": "Africa/Casablanca"}
        return [{"date_start": "2026-10-03", "spend": "30", "cpp": "3", "actions": [{"action_type": "purchase", "value": "2"}]}]
    monkeypatch.setattr(tools, "_meta_call", meta_call)
    result = await extra.campaign_daily_performance(principal, extra.DailyPerformance(store="irrakids", ad_account="act_123", campaign_id="555", start="2026-10-01", end="2026-10-04"))
    assert allowed_entity == [("irrakids", "123", "555")]
    params = calls[1][4]
    assert calls[1][2] is extra.meta._list_graph_edge_all
    assert calls[1][3] == "555/insights"
    assert json.loads(params["time_range"]) == {"since": "2026-10-01", "until": "2026-10-04"}
    assert params["time_increment"] == 1
    assert result["days"][0]["meta_cost_per_purchase"] == 15
    assert result["days"][0]["raw_meta"]["cpp"] == "3"
    assert result["range"]["timezone"] == "Africa/Casablanca"


@pytest.mark.asyncio
async def test_daily_performance_checks_account_before_any_provider_access(principal, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("Provider access must not happen")
    monkeypatch.setattr(tools, "_meta_call", fail)
    with pytest.raises(tools.ToolError):
        await extra.campaign_daily_performance(principal, extra.DailyPerformance(store="irrakids", ad_account="888", campaign_id="555", start="2026-10-01", end="2026-10-04"))


@pytest.mark.asyncio
async def test_product_order_summary_calls_real_contracts_and_preserves_denominators(principal, monkeypatch):
    calls = []
    async def backend(function, model, payload):
        calls.append((function, model, payload))
        return {"555": {"fulfilled_orders": 4, "paid_or_delivered_orders": 3, "delivery_rate": 75}} if "delivery_rate" in function else {"555": 3 if "paid" in function else 7}
    monkeypatch.setattr(tools, "backend_call", backend)
    result = await extra.product_order_summary(principal, extra.ProductOrderSummary(store="irrakids", product_ids=["555", "555"], start="2026-10-01", end="2026-10-04"))
    assert len(calls) == 3
    assert all(model == "OrdersCountRequest" and payload["names"] == ["555"] and payload["date_field"] == "processed" for _, model, payload in calls)
    assert result["products"]["555"] == {"orders_total": 7, "paid_orders_total": 3, "fulfilled_orders": 4, "paid_or_delivered_orders": 3, "delivery_rate": 75}


@pytest.mark.parametrize("changes", [{"product_ids": ["bad"]}, {"start": "2026-10-04", "end": "2026-10-01"}, {"start": "2024-01-01", "end": "2026-01-01"}])
def test_product_order_summary_rejects_invalid_selection(changes):
    with pytest.raises(ValidationError):
        extra.ProductOrderSummary(**{"store": "irrakids", "product_ids": ["555"], "start": "2026-10-01", "end": "2026-10-04", **changes})


@pytest.mark.asyncio
async def test_owner_cancellation_checks_ownership_and_is_idempotent(sandbox, principal, monkeypatch):
    from app import owner_analyzer
    job_id = str(uuid4())
    storage.put("job:" + job_id, {"actor": principal.subject, "store": "irrakids", "account": "123", "kind": "owner"})
    calls = []
    async def cancel(job, store=None):
        calls.append((job, store))
        return {"data": {"cancel_requested": True}}
    monkeypatch.setattr(owner_analyzer, "api_owner_analysis_cancel", cancel)
    args = extra.CancelAnalysis(store="irrakids", job_id=job_id, request_id=uuid4())
    assert (await extra.cancel_analysis(principal, args))["cancel_requested"] is True
    assert (await extra.cancel_analysis(principal, args))["replayed"] is True
    assert calls == [(job_id, "irrakids")]
    other = Principal("other@example.test", principal.stores, principal.scopes, "other")
    with pytest.raises(tools.ToolError, match="not found"):
        await extra.cancel_analysis(other, args)


@pytest.mark.asyncio
async def test_nonowner_analyzer_cancellation_is_truthfully_unsupported(sandbox, principal):
    job_id = str(uuid4())
    storage.put("job:" + job_id, {"actor": principal.subject, "store": "irrakids", "account": "123", "kind": "campaign"})
    with pytest.raises(tools.ToolError, match="only for owner"):
        await extra.cancel_analysis(principal, extra.CancelAnalysis(store="irrakids", job_id=job_id, request_id=uuid4()))


@pytest.mark.asyncio
async def test_campaign_snapshot_create_refresh_delete_preserves_real_dashboard_contract(sandbox, principal, allowed_entity, monkeypatch):
    calls = []
    async def info(*args):
        return {"currency": "USD"}
    async def compute(store, account, campaign, start, end):
        calls.append((store, account, campaign, start, end))
        return {"campaign_id": campaign, "range": {"start": start, "end": end}, "net_profit_mad": 45}
    monkeypatch.setattr(extra, "_account_info", info)
    monkeypatch.setattr(extra, "_compute_campaign_snapshot", compute)
    base = {"store": "irrakids", "ad_account": "123", "kind": "campaign", "target_id": "555"}
    absent = await extra.profit_snapshot(principal, extra.SnapshotRead(**base))
    create = extra.SnapshotChange(**base, operation="create", expected_hash=absent["expected_hash"], request_id=uuid4(), start="2026-10-01", end="2026-10-04")
    saved = await extra.change_profit_snapshot(principal, create)
    assert calls == [("irrakids", "123", "555", "2026-10-01", "2026-10-04")]
    assert saved["snapshot"]["net_profit_mad"] == 45
    assert (await extra.change_profit_snapshot(principal, create))["replayed"] is True
    assert len(calls) == 1
    refresh = extra.SnapshotChange(**base, operation="refresh", expected_hash=saved["expected_hash"], request_id=uuid4())
    refreshed = await extra.change_profit_snapshot(principal, refresh)
    assert refreshed["snapshot"]["created_at"] == saved["snapshot"]["created_at"]
    deleted = await extra.change_profit_snapshot(principal, extra.SnapshotChange(**base, operation="delete", expected_hash=refreshed["expected_hash"], request_id=uuid4()))
    assert deleted["deleted"] is True
    assert db.get_profit_campaign_card("irrakids", "123", "555") is None


@pytest.mark.asyncio
async def test_snapshot_stale_hash_and_currency_mismatch_never_overwrite(sandbox, principal, allowed_entity, monkeypatch):
    async def info(*args):
        return {"currency": "EUR"}
    monkeypatch.setattr(extra, "_account_info", info)
    base = {"store": "irrakids", "ad_account": "123", "target_id": "555", "operation": "create", "start": "2026-10-01", "end": "2026-10-04", "request_id": uuid4()}
    with pytest.raises(tools.ToolError, match="record changed"):
        await extra.change_profit_snapshot(principal, extra.SnapshotChange(**base, expected_hash="0" * 64))
    with pytest.raises(tools.ToolError, match="not verified as USD"):
        await extra.change_profit_snapshot(principal, extra.SnapshotChange(**{**base, "request_id": uuid4()}, expected_hash=tools.fingerprint(None)))
    assert db.get_profit_campaign_card("irrakids", "123", "555") is None


@pytest.mark.asyncio
async def test_snapshot_cas_prevents_ui_update_during_compute(sandbox, principal, allowed_entity, monkeypatch):
    original = {"campaign_id": "555", "range": {"start": "2026-10-01", "end": "2026-10-04"}, "net_profit_mad": 5}
    db.upsert_profit_campaign_card("irrakids", "123", "555", original)
    async def info(*args):
        return {"currency": "USD"}
    async def compute(*args):
        db.upsert_profit_campaign_card("irrakids", "123", "555", {**original, "ui_edit": "keep"})
        return {**original, "net_profit_mad": 99}
    monkeypatch.setattr(extra, "_account_info", info)
    monkeypatch.setattr(extra, "_compute_campaign_snapshot", compute)
    saved = db.get_profit_campaign_card("irrakids", "123", "555")
    with pytest.raises(tools.ToolError, match="changed during"):
        await extra.change_profit_snapshot(principal, extra.SnapshotChange(store="irrakids", ad_account="123", target_id="555", operation="refresh", expected_hash=tools.fingerprint(saved), request_id=uuid4()))
    assert db.get_profit_campaign_card("irrakids", "123", "555")["ui_edit"] == "keep"


@pytest.mark.asyncio
async def test_product_snapshot_all_account_calculation_is_blocked_and_cross_account_read_denied(sandbox, principal, allowed_entity):
    card_id = str(uuid4())
    db.upsert_profit_card("irrakids", card_id, {"campaigns": [{"campaign_id": "999"}]})
    with pytest.raises(tools.ToolError, match="cannot all be verified"):
        await extra.profit_snapshot(principal, extra.SnapshotRead(store="irrakids", ad_account="123", kind="product", target_id=card_id))
    with pytest.raises(tools.ToolError, match="scans default/all"):
        await extra.change_profit_snapshot(principal, extra.SnapshotChange(store="irrakids", ad_account="123", kind="product", target_id=card_id, operation="refresh", expected_hash="0" * 64, request_id=uuid4()))


@pytest.mark.asyncio
async def test_timeline_deletion_removes_one_exact_duplicate_and_is_idempotent(sandbox, principal):
    note = {"text": "Same note", "at": "2026-10-01T12:00:00Z"}
    db.set_campaign_meta("irrakids", "product_555", {"owner": "keep-owner", "timeline": [note, note, {"text": "Keep"}]})
    before = await extra.timeline_notes(principal, extra.TimelineNotes(store="irrakids", campaign_key="product_555"))
    args = extra.DeleteTimelineNote(store="irrakids", campaign_key="product_555", note_index=1, note_fingerprint=before["notes"][1]["note_fingerprint"], expected_hash=before["expected_hash"], request_id=uuid4())
    result = await extra.delete_timeline_note(principal, args)
    assert result["remaining_notes"] == 2
    assert db.get_campaign_meta("irrakids", "product_555") == {"owner": "keep-owner", "timeline": [note, {"text": "Keep"}]}
    assert (await extra.delete_timeline_note(principal, args))["replayed"] is True


@pytest.mark.asyncio
async def test_timeline_stale_record_or_note_fingerprint_preserves_content(sandbox, principal):
    db.set_campaign_meta("irrakids", "555", {"timeline": [{"text": "Keep"}]})
    before = await extra.timeline_notes(principal, extra.TimelineNotes(store="irrakids", campaign_key="555"))
    base = {"store": "irrakids", "campaign_key": "555", "note_index": 0, "expected_hash": before["expected_hash"], "request_id": uuid4()}
    with pytest.raises(tools.ToolError, match="exact timeline note"):
        await extra.delete_timeline_note(principal, extra.DeleteTimelineNote(**base, note_fingerprint="0" * 64))
    db.append_campaign_timeline("irrakids", "555", "New UI note")
    with pytest.raises(tools.ToolError, match="record changed"):
        await extra.delete_timeline_note(principal, extra.DeleteTimelineNote(**{**base, "request_id": uuid4()}, note_fingerprint=before["notes"][0]["note_fingerprint"]))
    assert len(db.get_campaign_meta("irrakids", "555")["timeline"]) == 2


def test_raw_cas_rejects_concurrent_ui_write_without_lost_updates(sandbox):
    db.set_campaign_meta("irrakids", "555", {"timeline": [{"text": "old"}]})
    previous = extra._setting("irrakids", "campaign_meta:555")
    db.append_campaign_timeline("irrakids", "555", "new")
    assert not extra._cas_setting("irrakids", "campaign_meta:555", previous, {"timeline": []})
    assert len(db.get_campaign_meta("irrakids", "555")["timeline"]) == 2


def test_extra_tool_definitions_have_scopes_and_no_arbitrary_execution():
    definitions = [tool.definition() for tool in extra.EXTRA_TOOLS]
    assert len(definitions) == 7
    assert len({value["name"] for value in definitions}) == 7
    assert all(value["securitySchemes"][0]["type"] == "oauth2" for value in definitions)
    assert all(value["inputSchema"]["additionalProperties"] is False for value in definitions)


@pytest.mark.asyncio
async def test_existing_campaign_calculator_runs_under_selected_account_token(monkeypatch):
    calls = []
    def compute(**kwargs):
        calls.append(kwargs)
        return {"campaign_id": kwargs["campaign_id"], "ad_account": kwargs["ad_account"]}
    monkeypatch.setattr(extra.importlib, "import_module", lambda name: SimpleNamespace(_compute_profit_campaign_card_sync=compute))
    def meta_call(store, account, function):
        assert (store, account) == ("irrakids", "123")
        return function()
    monkeypatch.setattr(tools, "_meta_call", meta_call)
    result = await extra._compute_campaign_snapshot("irrakids", "123", "555", "2026-10-01", "2026-10-04")
    assert result == {"campaign_id": "555", "ad_account": "123"}
    assert calls == [{"store": "irrakids", "ad_account": "123", "campaign_id": "555", "start": "2026-10-01", "end": "2026-10-04"}]


@pytest.mark.asyncio
async def test_reduced_account_grant_cannot_replay_snapshot_result(sandbox, principal, allowed_entity, monkeypatch):
    async def info(*args):
        return {"currency": "USD"}
    async def compute(*args):
        return {"campaign_id": "555", "range": {"start": "2026-10-01", "end": "2026-10-04"}}
    monkeypatch.setattr(extra, "_account_info", info)
    monkeypatch.setattr(extra, "_compute_campaign_snapshot", compute)
    args = extra.SnapshotChange(store="irrakids", ad_account="123", target_id="555", operation="create", expected_hash=tools.fingerprint(None), request_id=uuid4(), start="2026-10-01", end="2026-10-04")
    await extra.change_profit_snapshot(principal, args)
    reduced = Principal(principal.subject, {"irrakids": ("777",)}, principal.scopes, "changed")
    with pytest.raises(tools.ToolError, match="outside"):
        await extra.change_profit_snapshot(reduced, args)
