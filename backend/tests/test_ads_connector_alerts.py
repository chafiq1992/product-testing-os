import asyncio
import copy
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest
from pydantic import ValidationError

from app.ads_connector import alerts


def run(awaitable):
    return asyncio.run(awaitable)


@pytest.fixture
def monitor(monkeypatch):
    records, expiries = {}, {}
    lock = threading.RLock()
    clock = [2000000000.0]
    monkeypatch.setattr(alerts.time, "time", lambda: clock[0])

    def get(key):
        with lock:
            if expiries.get(key, float("inf")) <= clock[0]:
                records.pop(key, None)
            return copy.deepcopy(records.get(key))

    def create(key, value, ttl=None):
        with lock:
            if get(key) is not None:
                return False
            records[key] = copy.deepcopy(value)
            expiries[key] = clock[0] + ttl if ttl is not None else float("inf")
            return True

    def compare_update(key, expected, new, ttl=None):
        with lock:
            if get(key) != expected:
                return False
            records[key] = copy.deepcopy(new)
            expiries[key] = clock[0] + ttl if ttl is not None else float("inf")
            return True

    def delete_if(key, expected):
        with lock:
            if get(key) != expected:
                return False
            records.pop(key)
            return True

    def list_prefix(prefix, limit=100):
        with lock:
            return [(key, get(key)) for key in sorted(records) if key.startswith(prefix) and get(key) is not None][:limit]

    monkeypatch.setattr(alerts.storage, "get", get)
    monkeypatch.setattr(alerts.storage, "create", create)
    monkeypatch.setattr(alerts.storage, "compare_update", compare_update)
    monkeypatch.setattr(alerts.storage, "delete_if", delete_if, raising=False)
    monkeypatch.setattr(alerts.storage, "list_prefix", list_prefix)
    principal = SimpleNamespace(subject="owner@example.test", scopes={"ads:read", "ads:monitor"},
                                stores={"irrakids": ("123",)})
    data = {"campaigns": [{"campaign_id": "111", "name": "A", "spend": 200, "purchases": 0,
                           "cpp": None, "ctr": 1.5}], "currency": "USD",
            "account": {"timezone_name": "America/New_York"}}
    calls = []
    module = ModuleType("app.ads_connector.tools")

    def require_store(user, store):
        canonical = "irrakids" if store == "nouralibas" else store
        if canonical not in user.stores:
            raise PermissionError("Store denied")
        return canonical

    def require_account(user, store, account):
        account = account.removeprefix("act_")
        if account not in user.stores.get(require_store(user, store), ()):
            raise PermissionError("Account denied")
        return account

    async def overview_data(user, store, account, start, end):
        require_account(user, store, account)
        calls.append((store, account, start, end))
        return copy.deepcopy(data)

    module.require_store, module.require_account, module.overview_data = require_store, require_account, overview_data
    monkeypatch.setitem(sys.modules, "app.ads_connector.tools", module)
    return SimpleNamespace(records=records, principal=principal, data=data, calls=calls, clock=clock,
                           create=create, compare_update=compare_update, delete_if=delete_if)


def add_rule(monitor, **updates):
    body = {"store": "irrakids", "ad_account": "act_123", "name": "Waste guard",
            "metric": "spend_without_purchase", "operator": "gte", "threshold": 100,
            "window_days": 7}
    body.update(updates)
    return run(alerts.save_rule(monitor.principal, body))["rule"]


def inbox(monitor):
    return run(alerts.list_alerts(monitor.principal, "irrakids"))["alerts"]


def evaluate(monitor):
    return run(alerts.evaluate(monitor.principal, "irrakids", "123"))


def test_new_breach_is_saved_once_and_unchanged_state_stays_quiet(monitor):
    add_rule(monitor)
    first, second = evaluate(monitor), evaluate(monitor)
    assert [event["kind"] for event in first["events"]] == ["breach"]
    assert second["events"] == []
    event = inbox(monitor)[0]
    assert event["currency"] == "USD" and event["source"] == "Meta-reported metrics"
    assert event["action_taken"] is False
    assert event["range"]["timezone"] == "America/New_York"
    assert event["range"]["selection_timezone"] == "Africa/Casablanca"


def test_recovery_and_rebreach_cooldown_without_repeated_active_alerts(monitor):
    add_rule(monitor)
    evaluate(monitor)
    monitor.data["campaigns"][0]["purchases"] = 1
    assert evaluate(monitor)["events"][0]["kind"] == "recovery"
    monitor.data["campaigns"][0]["purchases"] = 0
    assert evaluate(monitor)["events"] == []
    monitor.clock[0] += 3601
    assert evaluate(monitor)["events"][0]["kind"] == "breach"
    monitor.clock[0] += 10000
    assert evaluate(monitor)["events"] == []
    assert len(inbox(monitor)) == 3


@pytest.mark.parametrize("bad", [None, "bad", float("nan"), float("inf"), True])
def test_missing_or_invalid_metric_is_unknown_not_zero(monitor, bad):
    add_rule(monitor)
    monitor.data["campaigns"][0]["purchases"] = bad
    result = evaluate(monitor)
    assert result["events"] == []
    assert result["skipped_unknown_or_below_sample"] == 1
    monitor.data["campaigns"][0]["purchases"] = 0
    assert len(evaluate(monitor)["events"]) == 1


def test_missing_metric_does_not_create_false_recovery(monitor):
    add_rule(monitor)
    evaluate(monitor)
    monitor.data["campaigns"][0]["purchases"] = None
    assert evaluate(monitor)["events"] == []
    assert len(inbox(monitor)) == 1


def test_sample_guards_are_respected_and_windows_share_one_provider_read(monitor):
    add_rule(monitor, metric="ctr", operator="lt", threshold=2, min_spend=250)
    add_rule(monitor, metric="purchases", operator="lt", threshold=2, min_purchases=1)
    result = evaluate(monitor)
    assert result["skipped_unknown_or_below_sample"] == 2
    assert len(monitor.calls) == 1
    monitor.data["campaigns"][0].update(spend=300, purchases=1)
    assert len(evaluate(monitor)["events"]) == 2


def test_rule_canonicalization_update_disable_delete_and_account_scope(monitor):
    rule = add_rule(monitor, store="nouralibas")
    assert (rule["store"], rule["ad_account"]) == ("irrakids", "123")
    updated = run(alerts.save_rule(monitor.principal,
        {"store": "irrakids", "rule_id": rule["rule_id"], "enabled": False}))["rule"]
    assert not updated["enabled"] and updated["revision"] == 2
    assert evaluate(monitor)["rules_evaluated"] == 0
    run(alerts.save_rule(monitor.principal,
        {"store": "irrakids", "rule_id": rule["rule_id"], "delete": True}))
    assert run(alerts.list_rules(monitor.principal, "irrakids"))["rules"] == []
    with pytest.raises(PermissionError):
        add_rule(monitor, ad_account="act_456")


def test_subject_scope_revocation_and_rule_count_limit(monitor):
    add_rule(monitor)
    other = SimpleNamespace(subject="other@example.test", scopes=monitor.principal.scopes, stores=monitor.principal.stores)
    assert run(alerts.list_rules(other, "irrakids"))["rules"] == []
    monitor.principal.stores["irrakids"] = ()
    assert run(alerts.list_rules(monitor.principal, "irrakids"))["rules"] == []
    with pytest.raises(PermissionError):
        evaluate(monitor)
    monitor.principal.stores["irrakids"] = ("123",)
    for _ in range(alerts.MAX_RULES - 1):
        add_rule(monitor)
    with pytest.raises(ValueError, match="At most"):
        add_rule(monitor)


@pytest.mark.parametrize("updates", [{"threshold": float("nan")}, {"threshold": -1},
    {"window_days": 31}, {"window_days": True}, {"min_spend": -1}, {"min_purchases": True},
    {"enabled": "true"}, {"metric": "profit"}, {"cooldown_minutes": 0}, {"unknown": 1}])
def test_invalid_rules_fail_before_storage(monitor, updates):
    with pytest.raises((ValidationError, ValueError)):
        add_rule(monitor, **updates)
    assert not any(key.startswith("ads-rule:") for key in monitor.records)


def test_durable_outbox_recovers_after_inbox_write_failure_even_if_metrics_missing(monitor, monkeypatch):
    add_rule(monitor)
    failed = [False]

    def fail_event_once(key, value, ttl=None):
        if key.startswith("ads-alert:") and not failed[0]:
            failed[0] = True
            raise RuntimeError("simulated process failure")
        return monitor.create(key, value, ttl)

    monkeypatch.setattr(alerts.storage, "create", fail_event_once)
    with pytest.raises(RuntimeError, match="simulated"):
        evaluate(monitor)
    monitor.data["campaigns"][0]["purchases"] = None
    evaluate(monitor)
    assert len(inbox(monitor)) == 1
    evaluate(monitor)
    assert len(inbox(monitor)) == 1


def test_competing_evaluator_does_not_delete_successors_lease(monitor, monkeypatch):
    add_rule(monitor)
    original_transition = alerts._transition
    successor = {"owner": "successor"}

    def expire_and_replace(*args, **kwargs):
        for key in list(monitor.records):
            if key.startswith("ads-monitor-lease:"):
                old = copy.deepcopy(monitor.records[key])
                monitor.compare_update(key, old, successor)
        return original_transition(*args, **kwargs)

    monkeypatch.setattr(alerts, "_transition", expire_and_replace)
    evaluate(monitor)
    leases = [v for k, v in monitor.records.items() if k.startswith("ads-monitor-lease:")]
    assert leases == [successor]
    assert evaluate(monitor)["status"] == "already_running"


def test_scheduler_rechecks_current_grants_and_skips_revoked_principal(monitor, monkeypatch):
    add_rule(monitor)
    auth_module = ModuleType("app.ads_connector.auth")
    auth_module.principal_for_subject = lambda subject: None
    monkeypatch.setitem(sys.modules, "app.ads_connector.auth", auth_module)
    result = run(alerts.tick())
    assert result["skipped_revoked_or_unauthorized"] == 1 and result["new_events"] == 0
    auth_module.principal_for_subject = lambda subject: monitor.principal
    monitor.principal.scopes = {"ads:read"}
    assert run(alerts.tick())["skipped_revoked_or_unauthorized"] == 1
    monitor.principal.scopes.add("ads:monitor")
    assert run(alerts.tick())["new_events"] == 1


def test_alerts_have_bounded_output_and_count_metadata(monitor):
    add_rule(monitor)
    monitor.data["campaigns"].append({**monitor.data["campaigns"][0], "campaign_id": "222"})
    evaluate(monitor)
    result = run(alerts.list_alerts(monitor.principal, "irrakids", limit=1))
    assert len(result["alerts"]) == 1 and result["total"] == 2 and result["has_more"]
    with pytest.raises(ValueError):
        run(alerts.list_alerts(monitor.principal, "irrakids", limit=1000))


def test_explicit_reporting_timezone_wins_and_missing_timezone_is_unknown(monitor):
    add_rule(monitor)
    monitor.data["range"] = {"timezone": "Asia/Tokyo"}
    assert evaluate(monitor)["events"][0]["range"]["timezone"] == "Asia/Tokyo"
    monitor.data.pop("range")
    monitor.data.pop("account")
    monitor.data["campaigns"].append({**monitor.data["campaigns"][0], "campaign_id": "222"})
    assert evaluate(monitor)["events"][0]["range"]["timezone"] == "unknown"


def test_scheduler_classifies_account_revocation_valueerror_as_denied(monitor, monkeypatch):
    add_rule(monitor)
    auth_module = ModuleType("app.ads_connector.auth")
    auth_module.principal_for_subject = lambda subject: monitor.principal
    monkeypatch.setitem(sys.modules, "app.ads_connector.auth", auth_module)
    module = sys.modules["app.ads_connector.tools"]

    def denied(*args):
        raise ValueError("Account is no longer granted")

    module.require_account = denied
    result = run(alerts.tick())
    assert result["skipped_revoked_or_unauthorized"] == 1
    assert result["evaluations"] == []
