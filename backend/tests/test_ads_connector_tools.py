import asyncio
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db
from app.ads_connector import auth, storage, tools, routes


def run(awaitable):
    return asyncio.run(awaitable)


@pytest.fixture
def environment(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + str(tmp_path / "tools.db"), connect_args={"check_same_thread": False})
    db.Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    monkeypatch.setattr(storage, "_engine", lambda: engine)
    monkeypatch.setenv("ADS_CONNECTOR_ENABLED", "1")
    monkeypatch.setenv("ADS_CONNECTOR_PUBLIC_URL", "https://pt.chattbase.site")
    monkeypatch.setenv("SYSTEM_ADMIN_USERS", json.dumps({"admin@test.example": "unit-test-password"}))
    monkeypatch.setenv("ADS_CONNECTOR_GRANTS", json.dumps({"admin@test.example": {"stores": {"irrakids": ["123"]}, "scopes": list(auth.SCOPES)}}))
    principal = auth.principal_for_subject("admin@test.example")
    yield principal
    engine.dispose()


@pytest.fixture
def client(environment):
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(routes.router)
    session = {"subject": environment.subject, "client_id": "test", "resource": auth.resource_url(),
               "stores": environment.stores, "scopes": list(environment.scopes), "expires_at": time.time() + 3600}
    storage.put("oauth:session:test", session, ttl=3600)
    token = auth._issue_tokens("test", session)["access_token"]
    with TestClient(app, base_url="https://pt.chattbase.site", headers={"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"}) as client:
        yield client


def rpc(client, name, arguments=None):
    return client.post("/ads-mcp", json={"jsonrpc": "2.0", "id": "1", "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}})


def action(principal, action_kind="metadata", target="456", **changes):
    return run(tools.prepare_action(principal, tools.Action(store="irrakids", action=action_kind, target_id=target, changes=changes)))


def execute(principal, preview, request_id=None):
    return run(tools.execute_action(principal, tools.Execute(preview_id=preview["preview_id"], request_id=request_id or uuid4())))


def test_legacy_initialization_discovery_and_schema(client):
    result = client.post("/ads-mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}).json()["result"]
    assert result["protocolVersion"] == "2025-11-25"
    assert result["capabilities"]["tools"]["listChanged"] is False
    listing = client.post("/ads-mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).json()["result"]["tools"]
    names = {t["name"] for t in listing}
    assert {"ads_overview", "start_analysis", "prepare_action", "execute_action", "alerts"} <= names
    assert all(t["inputSchema"]["additionalProperties"] is False for t in listing)
    assert next(t for t in listing if t["name"] == "execute_action")["annotations"]["destructiveHint"] is True


def test_modern_discovery_and_header_mismatch(client):
    headers = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "server/discover"}
    payload = {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}}
    response = client.post("/ads-mcp", json=payload, headers=headers)
    assert response.status_code == 200
    assert "2026-07-28" in response.json()["result"]["supportedVersions"]
    types = pytest.importorskip("mcp.types")
    types.DiscoverResult.model_validate(response.json()["result"])
    headers["Mcp-Method"] = "tools/call"
    assert client.post("/ads-mcp", json=payload, headers=headers).status_code == 400


def test_mcp_requires_token_and_origin(client):
    assert client.post("/ads-mcp", headers={"Authorization": ""}, json={}).status_code == 401
    assert rpc(client, "workspace_capabilities").json()["result"]["isError"] is False
    assert client.post("/ads-mcp", headers={"Origin": "https://evil.example"}, json={}).status_code == 403
    assert client.get("/ads-mcp").status_code == 405


@pytest.mark.parametrize("payload,code", [([], -32600), ({}, -32600), ({"jsonrpc": "2.0", "id": True, "method": "ping"}, -32600), ({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": []}, -32602)])
def test_invalid_rpc(client, payload, code):
    assert client.post("/ads-mcp", json=payload).json()["error"]["code"] == code


def test_parse_errors_notifications_body_limit_and_unknown_tool(client):
    assert client.post("/ads-mcp", content="{", headers={"Content-Type": "application/json"}).json()["error"]["code"] == -32700
    response = client.post("/ads-mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert response.status_code == 202 and response.content == b""
    assert client.post("/ads-mcp", content="x" * (routes.MAX_BODY + 1), headers={"Content-Type": "application/json"}).status_code == 413
    assert rpc(client, "raw_sql").json()["error"]["code"] == -32602


def test_strict_arguments_and_date_order_before_provider(client):
    bad = rpc(client, "ads_overview", {"store": "irrakids", "ad_account": "123", "start": "2026-11-03", "end": "2026-11-01", "api_key": "do-not-echo"})
    assert bad.json()["error"]["code"] == -32602
    assert "do-not-echo" not in bad.text


def test_scope_filter_and_enforcement(client, monkeypatch):
    monkeypatch.setenv("ADS_CONNECTOR_GRANTS", json.dumps({"admin@test.example": {"stores": {"irrakids": ["123"]}, "scopes": ["ads:read"]}}))
    tools_list = client.post("/ads-mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()["result"]["tools"]
    assert "execute_action" not in {t["name"] for t in tools_list}
    assert rpc(client, "prepare_action", {"store": "irrakids", "action": "metadata", "target_id": "456", "changes": {"owner": "x"}}).json()["result"]["isError"] is True


def test_store_and_entity_account_isolation(environment, monkeypatch):
    with pytest.raises(tools.ToolError):
        tools.require_store(environment, "irranova")
    assert tools.require_account(environment, "nouralibas", "act_123") == "123"
    monkeypatch.setattr(tools, "_meta_call", lambda *a, **k: {"id": "456", "account_id": "999"})
    with pytest.raises(tools.ToolError, match="belong"):
        run(tools.entity(environment, "irrakids", "123", "456"))


def test_exact_metadata_preview_normalizes_owner_and_nested_checks(environment):
    preview = action(environment, owner=" NOUR ", product_life_checks={"testing": {"checked": True}})
    assert preview["changes"]["owner"] == "nour"
    assert db.get_campaign_meta("irrakids", "456") == {}
    execute(environment, preview)
    assert db.get_campaign_meta("irrakids", "456")["product_life_checks"] == {"testing": {"checked": True}}


def test_action_replay_survives_preview_consumption_and_hash_binds_uuid(environment):
    preview = action(environment, owner="nour")
    request_id = uuid4()
    first = execute(environment, preview, request_id)
    second = execute(environment, preview, request_id)
    assert second["replayed"] is True and first["completed_at"] == second["completed_at"]
    other = action(environment, owner="other")
    with pytest.raises(tools.ToolError, match="different content"):
        execute(environment, other, request_id)


def test_stale_dashboard_edit_prevents_overwrite(environment):
    preview = action(environment, owner="nour")
    db.set_campaign_meta("irrakids", "456", {"owner": "changed-in-dashboard"})
    with pytest.raises(tools.ToolError, match="changed"):
        execute(environment, preview)
    assert db.get_campaign_meta("irrakids", "456")["owner"] == "changed-in-dashboard"


def test_transactional_cas_rechecks_after_initial_preview_read(environment):
    preview = action(environment, owner="nour")
    expected = preview["before"]
    db.set_campaign_meta("irrakids", "456", {"timeline": [{"text": "new"}]})
    with pytest.raises(tools.ToolError, match="changed"):
        tools._setting_action(tools.Action(store="irrakids", action="metadata", target_id="456", changes={"owner": "nour"}), expected)


def test_partial_analyzer_setting_preserves_other_values(environment, monkeypatch):
    from app import ads_analyzer_settings as settings
    original = settings.AnalyzerSettings(instructions="custom rule", language="French", target_cpa=12).model_dump()
    db.set_app_setting("irrakids", "ads_analyzer_settings", original)
    monkeypatch.setattr(settings, "model_catalog", lambda: {"source": "documented"})
    preview = action(environment, "analyzer_settings", "store", enabled=False)
    assert preview["changes"] == {**original, "enabled": False}
    execute(environment, preview)
    assert settings.get_settings("irrakids").model_dump() == {**original, "enabled": False}


@pytest.mark.parametrize("kind,changes", [("profit_costs", {"product_cost": -1}), ("profit_costs", {"product_cost": True}), ("campaign_status", {"status": "DELETED"}), ("metadata", {"timeline": []}), ("analysis_checks", {"checks": {"a": "yes"}})])
def test_invalid_admin_mutations(environment, kind, changes):
    with pytest.raises(tools.ToolError):
        action(environment, kind, **changes)


def test_costs_exchange_mapping_and_notes_use_existing_records(environment):
    execute(environment, action(environment, "profit_costs", "777", product_cost=120, service_delivery_cost=70))
    assert db.list_profit_costs("irrakids")["777"]["product_cost"] == 120
    execute(environment, action(environment, "exchange_rate", "store", rate=10))
    assert db.get_usd_to_mad_rate("irrakids") == 10
    execute(environment, action(environment, "mapping", "456", kind="product", id="777"))
    assert db.list_campaign_mappings("irrakids")["456"]["id"] == "777"
    execute(environment, action(environment, "timeline_note", "456", text="Budget idea only"))
    assert db.get_campaign_meta("irrakids", "456")["timeline"][0]["text"] == "Budget idea only"


def test_recommendation_done_and_timeline_are_saved_together(environment):
    db.set_app_setting("irrakids", "action_tasks", {"tasks": [{"id": "a", "done": False}, {"id": "b", "done": False}]})
    db.set_campaign_meta("irrakids", "456", {"timeline": [{"text": json.dumps({"type": "task", "id": "a", "done": False})}]})
    execute(environment, action(environment, "recommendation_done", "a", done=True))
    tasks = db.get_app_setting("irrakids", "action_tasks")["tasks"]
    assert tasks == [{"id": "a", "done": True}, {"id": "b", "done": False}]
    assert json.loads(db.get_campaign_meta("irrakids", "456")["timeline"][0]["text"])["done"] is True


def test_uncertain_failure_audit_lookup_and_retry_block(environment, monkeypatch):
    preview = action(environment, owner="nour")
    request_id = uuid4()
    async def failed(*a):
        raise TimeoutError("provider access_token=secret")
    monkeypatch.setattr(tools, "_apply", failed)
    with pytest.raises(TimeoutError):
        execute(environment, preview, request_id)
    record = run(tools.audit(environment, tools.Audit(request_id=request_id)))["records"][0]
    assert record["status"] == "needs_reconciliation"
    assert "secret" not in json.dumps(record)
    with pytest.raises(tools.ToolError, match="uncertain outcome"):
        execute(environment, preview, request_id)


def test_retry_and_history_obey_current_grants(environment):
    preview = action(environment, owner="nour")
    request_id = uuid4()
    execute(environment, preview, request_id)
    revoked = SimpleNamespace(subject=environment.subject, stores={}, scopes=environment.scopes)
    with pytest.raises(tools.ToolError, match="Store"):
        execute(revoked, preview, request_id)
    assert run(tools.audit(revoked, tools.Audit(request_id=request_id)))["records"] == []


def test_nested_errors_and_credentials_are_not_returned(client, monkeypatch):
    async def result(*a):
        return {"failures": {"456": "access_token=secret"}, "data": {"error": "bad https://x?api_key=secret", "email": "private@example.test"}, "note": "Bearer abcdef secret access_token=xyz"}
    monkeypatch.setitem(routes.REGISTRY, "test_sensitive", tools.Tool("test_sensitive", "test", tools.Empty, result))
    response = rpc(client, "test_sensitive")
    assert "xyz" not in response.text and "abcdef" not in response.text and "private@example.test" not in response.text
    assert "api_key=secret" not in response.text


def test_rule_create_retry_delete_through_mcp(client):
    request_id = str(uuid4())
    body = {"store": "irrakids", "ad_account": "123", "request_id": request_id, "metric": "spend_without_purchase", "threshold": 50}
    first = rpc(client, "save_alert_rule", body).json()["result"]["structuredContent"]
    replay = rpc(client, "save_alert_rule", body).json()["result"]["structuredContent"]
    assert first["rule"]["rule_id"] == replay["rule"]["rule_id"] and replay["replayed"]
    response = rpc(client, "save_alert_rule", {"store": "irrakids", "rule_id": first["rule"]["rule_id"], "delete": True, "request_id": str(uuid4())})
    assert response.json()["result"]["structuredContent"]["deleted"] is True


def test_scheduler_disabled_on_web_and_requires_secret(client, monkeypatch):
    monkeypatch.setenv("WORKER_LOOPS", "0")
    assert client.post("/api/ads-connector/scheduler/tick").status_code == 503
    monkeypatch.setenv("WORKER_LOOPS", "1")
    assert client.post("/api/ads-connector/scheduler/tick").status_code == 401
    monkeypatch.setenv("ADS_CONNECTOR_SCHEDULER_SECRET", "a" * 32)
    response = client.post("/api/ads-connector/scheduler/tick", headers={"X-Ads-Connector-Key": "a" * 32})
    assert response.status_code == 200 and response.json()["new_events"] == 0


def test_analyzer_start_is_idempotent_and_job_account_owned(environment, monkeypatch):
    calls = []
    job_id = str(uuid4())
    async def verified(*a, **k):
        return {"id": "456", "account_id": "123"}
    async def backend(function, *a, **kwargs):
        calls.append(function)
        return {"job_id": job_id} if "status" not in function else {"status": "done", "result": {"recommendations": ["check stock"]}}
    monkeypatch.setattr(tools, "entity", verified)
    monkeypatch.setattr(tools, "backend_call", backend)
    args = tools.Analyze(store="irrakids", ad_account="123", start="2026-11-01", end="2026-11-03", campaign_ids=["456"], request_id=uuid4())
    assert run(tools.start_analysis(environment, args))["job_id"] == job_id
    assert run(tools.start_analysis(environment, args))["replayed"]
    assert calls == ["api_campaign_analyze"]
    assert run(tools.analysis_status(environment, tools.Job(store="irrakids", job_id=job_id)))["status"] == "done"
    other = SimpleNamespace(subject="other@test.example", stores=environment.stores, scopes=environment.scopes)
    with pytest.raises(tools.ToolError, match="not found"):
        run(tools.analysis_status(other, tools.Job(store="irrakids", job_id=job_id)))


@pytest.mark.parametrize("era", ["modern", "legacy"])
def test_official_sdk_client_can_discover_list_and_call(client, era):
    httpx2 = pytest.importorskip("httpx2")
    session_module = pytest.importorskip("mcp.client.session")
    transport_module = pytest.importorskip("mcp.client.streamable_http")
    if not hasattr(session_module.ClientSession, "discover"):
        pytest.skip("Modern client conformance requires MCP SDK 2.x")

    async def connect():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=client.app), headers={"Authorization": client.headers["authorization"]}) as http:
            async with transport_module.streamable_http_client("https://pt.chattbase.site/ads-mcp", http_client=http) as streams:
                async with session_module.ClientSession(streams[0], streams[1]) as session:
                    if era == "modern":
                        discovered = await session.discover()
                        assert "2026-07-28" in discovered.supported_versions
                    else:
                        initialized = await session.initialize()
                        assert initialized.protocol_version in routes.VERSIONS
                    listing = await session.list_tools()
                    assert "campaign_daily_performance" in {tool.name for tool in listing.tools}
                    result = await session.call_tool("workspace_capabilities", {})
                    assert not result.is_error
                    assert result.structured_content["stores"] == {"irrakids": ["123"]}
    run(connect())
