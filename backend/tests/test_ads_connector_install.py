import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
INSTALLER = ROOT / "deploy/install-ads-connector.py"


def source_tree(tmp_path, missing=False):
    app = tmp_path / "backend/app"
    app.mkdir(parents=True)
    for name in ("owner_analyzer.py", "purchase_orders.py", "ads_analyzer_settings.py", "meta_connection.py"):
        (app / name).write_text("# existing source\n")
    functions = ("api_campaign_analyze", "api_campaign_analyze_status", "api_analyze_all_campaigns", "api_analyze_all_status",
                 "api_campaign_adset_orders", "api_products_brief", "api_product_variants_inventory", "_invalidate_caches_for_status_change")
    text = "# USER CHANGE: keep this exactly\nfrom fastapi import FastAPI\napp = FastAPI(title='Existing')\n"
    text += "\n".join(f"def {name}():\n    pass\n" for name in functions if not missing or name != "api_campaign_analyze")
    text += "\napp.mount('/', object()) # existing catch-all\n"
    (app / "main.py").write_text(text)
    return app, text


def invoke(root, apply=False):
    return subprocess.run([sys.executable, str(INSTALLER), "--source-root", str(root), "--bundle-root", str(ROOT), *(["--apply"] if apply else [])],
                          capture_output=True, text=True)


def test_installer_preflight_is_read_only(tmp_path):
    app, text = source_tree(tmp_path)
    response = invoke(tmp_path)
    assert response.returncode == 0, response.stderr
    assert json.loads(response.stdout)["status"] == "READY"
    assert (app / "main.py").read_text() == text
    assert not (app / "ads_connector").exists()
    assert not (tmp_path / ".ads-connector-backups").exists()


def test_overlay_preserves_other_source_and_routes_precede_catch_all(tmp_path):
    app, text = source_tree(tmp_path)
    response = invoke(tmp_path, apply=True)
    assert response.returncode == 0, response.stderr
    data = json.loads(response.stdout)
    patched = (app / "main.py").read_text()
    assert "# USER CHANGE: keep this exactly" in patched
    assert patched.index("app.include_router(_ads_connector_router)") < patched.index("app.mount")
    assert (Path(data["backup"]) / "main.py").read_text() == text
    assert (app / "ads_connector/auth.py").is_file()
    assert data["deployed"] is False and data["runtime_configured"] is False
    check = invoke(tmp_path)
    assert check.returncode == 0 and json.loads(check.stdout)["router_already_present"] is True
    assert patched.count("app.include_router(_ads_connector_router)") == 1
    assert patched.count("_register_ads_connector_paths()") == 1


def test_incompatible_source_fails_without_writing(tmp_path):
    app, text = source_tree(tmp_path, missing=True)
    response = invoke(tmp_path, apply=True)
    assert response.returncode != 0
    assert "api_campaign_analyze" in response.stderr
    assert (app / "main.py").read_text() == text
    assert not (app / "ads_connector").exists()
