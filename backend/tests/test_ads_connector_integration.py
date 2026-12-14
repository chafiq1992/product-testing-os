from types import SimpleNamespace

from app.ads_connector.integration import SELF_VERIFIED_CONNECTOR_PATHS, register_self_verified_paths


def test_only_exact_self_verified_connector_paths_are_registered():
    existing = frozenset({"/api/shopify/oauth/callback", "/api/social-agent/scheduler/tick"})
    gate = SimpleNamespace(SELF_VERIFIED_PATHS=existing, PUBLIC_PATHS=frozenset({"/api/auth/login"}))
    assert register_self_verified_paths(gate)
    assert gate.SELF_VERIFIED_PATHS == existing | SELF_VERIFIED_CONNECTOR_PATHS
    assert gate.PUBLIC_PATHS == frozenset({"/api/auth/login"})
    for path in ("/api/ads-connector/admin", "/api/ads-connector/oauth/not-a-route", "/api/meta/campaigns", "/api/profit_costs"):
        assert path not in gate.SELF_VERIFIED_PATHS
    assert register_self_verified_paths(gate)
    assert len(gate.SELF_VERIFIED_PATHS) == len(existing) + 5


def test_older_app_without_gate_needs_no_policy_change(monkeypatch):
    import sys
    monkeypatch.delitem(sys.modules, "app.auth_gate", raising=False)
    assert not register_self_verified_paths()
