"""Apply only the Ads Manager connector overlay to an existing source checkout.

Default is a read-only preflight. --apply writes a timestamped backup and adds
routes before the static catch-all. It never copies the development main.py,
changes runtime credentials, restarts containers, installs cron or changes ads.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from datetime import datetime, timezone


BLOCK = '''
# Private ChatGPT Ads Manager connector (explicit opt-in configuration).
from app.ads_connector.auth import router as _ads_connector_auth_router
from app.ads_connector.routes import router as _ads_connector_router
from app.ads_connector.integration import register_self_verified_paths as _register_ads_connector_paths
_register_ads_connector_paths()
app.include_router(_ads_connector_auth_router)
app.include_router(_ads_connector_router)
'''

REQUIRED = {"api_campaign_analyze", "api_campaign_analyze_status", "api_analyze_all_campaigns",
            "api_analyze_all_status", "api_campaign_adset_orders", "api_products_brief",
            "api_product_variants_inventory", "_invalidate_caches_for_status_change"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--bundle-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = args.source_root.resolve(strict=True)
    source = args.bundle_root.resolve(strict=True)
    main_file = root / "backend/app/main.py"
    original = main_file.read_text(encoding="utf-8")
    tree = ast.parse(original)
    functions = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    missing = sorted(REQUIRED - functions)
    for filename in ("owner_analyzer.py", "purchase_orders.py", "ads_analyzer_settings.py", "meta_connection.py"):
        if not (root / "backend/app" / filename).is_file():
            missing.append(filename)
    if missing:
        raise SystemExit("Incompatible source; missing: " + ", ".join(missing))
    app_nodes = [node for node in tree.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "app" for target in node.targets)
                 and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id == "FastAPI"]
    if len(app_nodes) != 1:
        raise SystemExit("Expected exactly one top-level app = FastAPI(...) assignment")
    bundled = source / "backend/app/ads_connector"
    files = sorted(bundled.glob("*.py"))
    if len(files) < 6:
        raise SystemExit("Incomplete connector bundle")
    for path in files:
        compile(path.read_text(encoding="utf-8"), str(path), "exec")
    already = "from app.ads_connector.routes import router as _ads_connector_router" in original
    lines = original.splitlines(keepends=True)
    patched = original if already else "".join(lines[:app_nodes[0].end_lineno]) + BLOCK + "".join(lines[app_nodes[0].end_lineno:])
    if already and "_register_ads_connector_paths()" not in patched:
        marker = "app.include_router(_ads_connector_router)"
        assert patched.count(marker) == 1, "Expected exactly one connector registration"
        patched = patched.replace(marker, marker + "\nfrom app.ads_connector.integration import register_self_verified_paths as _register_ads_connector_paths\n_register_ads_connector_paths()", 1)
    ast.parse(patched)
    report = {"status": "READY" if not args.apply else "APPLIED", "source_root": str(root),
              "main_sha256_before": hashlib.sha256(original.encode()).hexdigest(), "router_already_present": already,
              "files": [path.name for path in files], "deployed": False, "runtime_configured": False}
    if args.apply:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = root / ".ads-connector-backups" / stamp
        backup.mkdir(parents=True, exist_ok=False)
        shutil.copy2(main_file, backup / "main.py")
        target = root / "backend/app/ads_connector"
        if target.exists():
            shutil.copytree(target, backup / "ads_connector")
        target.mkdir(parents=True, exist_ok=True)
        for path in files:
            shutil.copy2(path, target / path.name)
        if patched != original:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=main_file.parent, delete=False, newline="") as stream:
                stream.write(patched)
                pending = Path(stream.name)
            pending.replace(main_file)
        report["backup"] = str(backup)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
