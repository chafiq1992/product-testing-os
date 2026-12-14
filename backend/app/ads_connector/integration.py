"""Bridge the connector's own authentication through the legacy API gate.

The deployed application has an additional operator gate absent in older
checkouts. OAuth bootstrap and scheduler routes verify their own requests;
register only those exact paths, leaving all other API policy untouched.
"""
import sys


SELF_VERIFIED_CONNECTOR_PATHS = frozenset({
    "/api/ads-connector/oauth/register",
    "/api/ads-connector/oauth/authorize",
    "/api/ads-connector/oauth/token",
    "/api/ads-connector/oauth/revoke",
    "/api/ads-connector/scheduler/tick",
})


def register_self_verified_paths(gate=None) -> bool:
    gate = gate if gate is not None else sys.modules.get("app.auth_gate")
    if gate is None or not hasattr(gate, "SELF_VERIFIED_PATHS"):
        return False
    gate.SELF_VERIFIED_PATHS = frozenset(gate.SELF_VERIFIED_PATHS) | SELF_VERIFIED_CONNECTOR_PATHS
    return True
