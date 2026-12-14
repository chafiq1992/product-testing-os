"""Account-scoped metric monitors and a durable, deduplicated alert inbox.

Alerts describe Meta-reported metrics. They never change campaigns or invoke an
AI model. The inbox is polled by connector tools; it is not a push delivery API.
"""
from __future__ import annotations

import hashlib
import math
import time
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import storage

MAX_RULES = 50
SCAN_LIMIT = 9999
ALERT_RETENTION_SECONDS = 90 * 86400
_TZ = ZoneInfo("Africa/Casablanca")


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    store: str = Field(min_length=1, max_length=60)
    ad_account: str = Field(min_length=1, max_length=40)
    name: str = Field(default="Metric monitor", min_length=1, max_length=120)
    metric: Literal["spend", "cpp", "purchases", "ctr", "spend_without_purchase"]
    operator: Literal["gt", "gte", "lt", "lte"] = "gt"
    threshold: float = Field(ge=0, allow_inf_nan=False)
    min_spend: float = Field(default=0, ge=0, allow_inf_nan=False)
    min_purchases: int = Field(default=0, ge=0, le=100000000, strict=True)
    window_days: int = Field(default=7, ge=1, le=30, strict=True)
    cooldown_minutes: int = Field(default=60, ge=5, le=10080, strict=True)
    enabled: bool = Field(default=True, strict=True)


def _subject_key(principal) -> str:
    return hashlib.sha256(principal.subject.encode("utf-8")).hexdigest()


def _scope(principal, *scopes: str) -> None:
    if not set(scopes).issubset(set(principal.scopes)):
        raise PermissionError("Required connector scope is not granted")


def _prefix(principal, kind: str) -> str:
    return f"{kind}:{_subject_key(principal)}:"


def _store(principal, store: str) -> str:
    from .tools import require_store
    return require_store(principal, store)


def _account(principal, store: str, account: str) -> str:
    from .tools import require_account
    return require_account(principal, store, account)


def _visible(principal, record: dict, store: str) -> bool:
    if record.get("subject") != principal.subject or record.get("store") != store:
        return False
    try:
        _account(principal, store, record["ad_account"])
        return True
    except (KeyError, ValueError, PermissionError):
        return False


def _scan(prefix: str):
    rows = storage.list_prefix(prefix, limit=SCAN_LIMIT + 1)
    if len(rows) > SCAN_LIMIT:
        # Failing explicitly avoids silently dropping configured monitors.
        raise RuntimeError("Alert record scan limit reached; archive old records before continuing")
    return rows


async def list_rules(principal, store: str) -> dict:
    _scope(principal, "ads:read")
    store = _store(principal, store)
    rows = await run_in_threadpool(_scan, _prefix(principal, "ads-rule"))
    rules = [record for _, record in rows if _visible(principal, record, store) and not record.get("deleted")]
    rules.sort(key=lambda item: (item.get("name", ""), item["rule_id"]))
    return {"rules": rules, "total": len(rules), "max_rules_per_user": MAX_RULES,
            "delivery": "connector_inbox", "push_notifications": False}


def _save_rule(principal, args: dict) -> dict:
    _scope(principal, "ads:monitor", "ads:read")
    args = dict(args)
    store = _store(principal, str(args.get("store") or ""))
    rule_id = args.pop("rule_id", None)
    delete = args.pop("delete", False)
    if not isinstance(delete, bool):
        raise ValueError("delete must be a boolean")
    if rule_id:
        rule_id = str(UUID(str(rule_id)))
    elif delete:
        raise ValueError("rule_id is required for deletion")
    key = _prefix(principal, "ads-rule") + (rule_id or str(uuid4()))
    existing = storage.get(key) if rule_id else None
    if rule_id and (not existing or not _visible(principal, existing, store)):
        raise ValueError("Rule not found in this scope")
    if delete:
        if set(args) != {"store"}:
            raise ValueError("Delete accepts only store, rule_id and delete")
        # Keep a disabled tombstone: no lease or history can accidentally revive
        # the rule, and the audit/recovery history remains interpretable.
        updated = {**existing, "enabled": False, "deleted": True, "updated_at": time.time()}
    else:
        body = {name: existing[name] for name in Rule.model_fields if existing and name in existing}
        body.update(args)
        body["store"] = store
        body["ad_account"] = _account(principal, store, str(body.get("ad_account") or ""))
        validated = Rule.model_validate(body).model_dump()
        if not existing:
            rows = _scan(_prefix(principal, "ads-rule"))
            if len([r for _, r in rows if not r.get("deleted")]) >= MAX_RULES:
                raise ValueError(f"At most {MAX_RULES} alert rules are supported per user")
        updated = {**validated, "subject": principal.subject, "rule_id": key.rsplit(":", 1)[1],
                   "created_at": existing.get("created_at") if existing else time.time(),
                   "updated_at": time.time(), "revision": int((existing or {}).get("revision", 0)) + 1,
                   "deleted": False}
    if existing:
        if not storage.compare_update(key, existing, updated):
            raise ValueError("Rule changed concurrently; read it and retry")
    elif not storage.create(key, updated):
        raise ValueError("Rule changed concurrently; read it and retry")
    return {"rule": updated, "deleted": delete, "delivery": "connector_inbox"}


async def save_rule(principal, args: dict) -> dict:
    _scope(principal, "ads:monitor", "ads:read")
    lease_key = _prefix(principal, "ads-rule-save") + "lock"
    lease = {"owner": str(uuid4())}
    if not await run_in_threadpool(storage.create, lease_key, lease, ttl=30):
        raise RuntimeError("An alert rule is being saved; retry shortly")
    try:
        return await run_in_threadpool(_save_rule, principal, args)
    finally:
        await run_in_threadpool(storage.delete_if, lease_key, lease)


async def list_alerts(principal, store: str, limit: int = 50) -> dict:
    _scope(principal, "ads:read")
    store = _store(principal, store)
    if isinstance(limit, bool) or not 1 <= limit <= 200:
        raise ValueError("limit must be between 1 and 200")
    rows = await run_in_threadpool(_scan, _prefix(principal, "ads-alert"))
    alerts = [record for _, record in rows if _visible(principal, record, store)]
    alerts.sort(key=lambda item: (item["created_at"], item["alert_id"]), reverse=True)
    return {"alerts": alerts[:limit], "total": len(alerts), "has_more": len(alerts) > limit,
            "retention_days": 90, "delivery": "connector_inbox", "push_notifications": False}


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def _metric(rule: dict, campaign: dict):
    spend, purchases = _number(campaign.get("spend")), _number(campaign.get("purchases"))
    if rule["min_spend"] > 0 and (spend is None or spend < rule["min_spend"]):
        return None
    if rule["min_purchases"] > 0 and (purchases is None or purchases < rule["min_purchases"]):
        return None
    if rule["metric"] == "spend_without_purchase":
        # Missing purchases is unknown, not evidence of zero purchases.
        return spend if purchases == 0 else (0.0 if purchases is not None else None)
    return _number(campaign.get(rule["metric"]))


def _breach(rule: dict, value: float) -> bool:
    threshold = rule["threshold"]
    return {"gt": value > threshold, "gte": value >= threshold,
            "lt": value < threshold, "lte": value <= threshold}[rule["operator"]]


def _flush_pending(state_key: str, state: dict) -> dict:
    pending = state.get("pending_event")
    if not pending:
        return state
    # An event ID is fixed by the persisted state generation. A crash between
    # recording a transition and writing its inbox item is retried idempotently.
    storage.create(pending["key"], pending["event"], ttl=ALERT_RETENTION_SECONDS)
    cleared = {**state, "pending_event": None}
    if storage.compare_update(state_key, state, cleared):
        return cleared
    return storage.get(state_key) or cleared


def _transition(principal, rule: dict, campaign: dict, value: float, context: dict) -> dict | None:
    campaign_id = str(campaign.get("campaign_id") or campaign.get("id") or "")
    if not campaign_id.isdigit():
        return None
    state_key = _prefix(principal, "ads-alert-state") + f"{rule['rule_id']}:{campaign_id}"
    now = time.time()
    for _ in range(4):
        previous = storage.get(state_key)
        if previous:
            previous = _flush_pending(state_key, previous)
        old = previous or {}
        active = _breach(rule, value)
        was_active = bool(old.get("active"))
        notified = bool(old.get("notified"))
        last_breach = float(old.get("last_breach_at") or 0)
        kind = None
        if active and (not was_active or not notified):
            if now - last_breach >= rule["cooldown_minutes"] * 60:
                kind = "breach"
        elif not active and was_active and notified:
            kind = "recovery"
        generation = int(old.get("generation") or 0) + (1 if kind else 0)
        next_state = {"active": active, "notified": (True if kind == "breach" else notified) if active else False,
                      "last_breach_at": now if kind == "breach" else last_breach,
                      "generation": generation, "last_evaluated_at": now, "value": value,
                      "pending_event": None}
        event = None
        if kind:
            alert_id = f"{rule['rule_id']}:{campaign_id}:{generation}"
            event = {"alert_id": alert_id, "subject": principal.subject, "rule_id": rule["rule_id"],
                     "rule_name": rule["name"], "store": rule["store"], "ad_account": rule["ad_account"],
                     "campaign_id": campaign_id, "campaign_name": campaign.get("name") or campaign.get("campaign_name"),
                     "kind": kind, "metric": rule["metric"], "operator": rule["operator"],
                     "threshold": rule["threshold"], "value": value, "created_at": now,
                     "currency": context.get("currency"), "range": context["range"],
                     "source": "Meta-reported metrics", "action_taken": False,
                     "message": f"{rule['name']}: {rule['metric']} {'breached' if kind == 'breach' else 'recovered'} ({value:g})"}
            next_state["pending_event"] = {"key": _prefix(principal, "ads-alert") + alert_id, "event": event}
        won = (storage.create(state_key, next_state) if previous is None
               else storage.compare_update(state_key, previous, next_state))
        if won:
            _flush_pending(state_key, next_state)
            return event
    raise RuntimeError("Monitor state changed concurrently; retry evaluation")


async def evaluate(principal, store: str, ad_account: str) -> dict:
    _scope(principal, "ads:read", "ads:monitor")
    store = _store(principal, store)
    ad_account = _account(principal, store, ad_account)
    rules = (await list_rules(principal, store))["rules"]
    rules = [r for r in rules if r.get("enabled") and not r.get("deleted") and r["ad_account"] == ad_account]
    lease_key = _prefix(principal, "ads-monitor-lease") + f"{store}:{ad_account}"
    lease = {"owner": str(uuid4())}
    if not await run_in_threadpool(storage.create, lease_key, lease, ttl=180):
        return {"status": "already_running", "rules_evaluated": 0, "events": []}
    events, skipped, observed = [], 0, 0
    try:
        from .tools import overview_data
        today = datetime.now(_TZ).date()
        windows = {}
        for rule in rules:
            pending_states = await run_in_threadpool(_scan,
                _prefix(principal, "ads-alert-state") + f"{rule['rule_id']}:")
            for state_key, state in pending_states:
                if state.get("pending_event"):
                    await run_in_threadpool(_flush_pending, state_key, state)
            days = rule["window_days"]
            start, end = (today - timedelta(days=days - 1)).isoformat(), today.isoformat()
            if days not in windows:
                windows[days] = await overview_data(principal, store, ad_account, start, end)
            data = windows[days]
            account_info = data.get("account") or data.get("ad_account") or {}
            context = {"range": {"start": start, "end": end,
                                  "timezone": (data.get("range") or {}).get("timezone")
                                              or account_info.get("timezone_name") or "unknown",
                                  "selection_timezone": "Africa/Casablanca"},
                       "currency": data.get("currency") or account_info.get("currency")}
            for campaign in data.get("campaigns") or []:
                value = _metric(rule, campaign)
                if value is None:
                    skipped += 1
                    continue
                observed += 1
                event = await run_in_threadpool(_transition, principal, rule, campaign, value, context)
                if event:
                    events.append(event)
        return {"status": "evaluated", "rules_evaluated": len(rules), "observations": observed,
                "skipped_unknown_or_below_sample": skipped, "events": events,
                "delivery": "connector_inbox", "push_notifications": False}
    finally:
        # CAS prevents a slow evaluator deleting a successor's expired lease.
        delete_if = getattr(storage, "delete_if", None)
        if delete_if:
            await run_in_threadpool(delete_if, lease_key, lease)
        # Otherwise retain this short lease until expiry; never blindly delete.


async def tick() -> dict:
    """Worker-only caller must authenticate its scheduler before invoking this."""
    from .auth import principal_for_subject
    rows = await run_in_threadpool(_scan, "ads-rule:")
    scopes = {(r["subject"], r["store"], r["ad_account"]) for _, r in rows
              if r.get("enabled") and not r.get("deleted")}
    results, denied = [], 0
    for subject, store, account in sorted(scopes):
        principal = await run_in_threadpool(principal_for_subject, subject)
        if not principal:
            denied += 1
            continue
        try:
            _scope(principal, "ads:read", "ads:monitor")
            _account(principal, _store(principal, store), account)
        except (PermissionError, ValueError):
            denied += 1
            continue
        try:
            result = await evaluate(principal, store, account)
            results.append({"store": store, "ad_account": account, **result})
        except PermissionError:
            denied += 1
        except Exception:
            # Provider errors can contain sensitive URLs; don't persist them.
            results.append({"store": store, "ad_account": account, "status": "error",
                            "error": "Monitor evaluation failed; check backend health"})
    return {"evaluations": results, "skipped_revoked_or_unauthorized": denied,
            "new_events": sum(len(r.get("events", [])) for r in results)}
