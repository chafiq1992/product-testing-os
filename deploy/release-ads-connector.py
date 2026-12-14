"""Targeted on-server release of the approved Ads Manager connector overlay.

Run on the production host from its private release directory. Secrets stay on
the server. The new image inherits the currently running image, adds only this
feature, and passes PostgreSQL/OAuth/MCP acceptance before the service swap.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
from zipfile import ZipFile

ROOT = Path("/opt/pto")
RELEASE = Path(__file__).resolve().parent
TAG = RELEASE.name
EXPECTED_ARCHIVE = "13f15dace1b0a9733785c603774fbc78cfb756b50456f2cc49b08060e686ff30"


def run(command, *, capture=False, env=None):
    return subprocess.run(command, cwd=ROOT, check=True, text=True, capture_output=capture, env=env)


def output(command):
    return run(command, capture=True).stdout.strip()


def replace_settings(path, changes):
    existing = path.read_text()
    lines = [line for line in existing.splitlines() if line.split("=", 1)[0].strip() not in changes]
    lines.extend(key + "=" + str(value) for key, value in changes.items())
    pending = path.with_name(path.name + ".ads-connector-pending")
    pending.write_text("\n".join(lines) + "\n")
    pending.chmod(path.stat().st_mode & 0o777)
    pending.replace(path)


def main():
    assert RELEASE.parent == ROOT / "releases" and TAG.startswith("ads-connector-")
    archive = RELEASE / "ads-manager-deployment-overlay.zip"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == EXPECTED_ARCHIVE, "Archive hash mismatch"
    assert not (RELEASE / "release.json").exists(), "This release already has a ledger; review it before retrying"
    base_id = output(["docker", "inspect", "--format", "{{.Image}}", "pto-web-1"])
    worker_id = output(["docker", "inspect", "--format", "{{.Image}}", "pto-worker-1"])
    assert base_id == worker_id, "Web and worker run different images; explicit reconciliation is needed"
    original_image = output(["docker", "inspect", "--format", "{{.Config.Image}}", "pto-web-1"])
    assert output(["docker", "image", "inspect", "--format", "{{.Id}}", original_image]) == base_id, "Original tag moved since the running release"
    source_main = ROOT / "src/backend/app/main.py"
    live_hash = output(["docker", "compose", "exec", "-T", "web", "python", "-c",
                        "import pathlib,hashlib; print(hashlib.sha256(pathlib.Path('/app/app/main.py').read_bytes()).hexdigest())"])
    assert hashlib.sha256(source_main.read_bytes()).hexdigest() == live_hash, "Source differs from live main.py"
    for file in ("app.env", ".env"):
        shutil.copy2(ROOT / file, RELEASE / (file.lstrip(".") + ".before"))
        (RELEASE / (file.lstrip(".") + ".before")).chmod(0o600)
    old_cron = subprocess.run(["crontab", "-l"], text=True, capture_output=True)
    assert old_cron.returncode in (0, 1)
    (RELEASE / "crontab.before").write_text(old_cron.stdout)
    (RELEASE / "crontab.before").chmod(0o600)
    bundle = RELEASE / "bundle"
    bundle.mkdir(exist_ok=False)
    with ZipFile(archive) as zipped:
        for name in zipped.namelist():
            assert (bundle / name).resolve().is_relative_to(bundle.resolve()), "Invalid archive path"
        zipped.extractall(bundle)
    manifest = json.loads((bundle / "MANIFEST.json").read_text())
    for filename, expected in manifest["files"].items():
        assert hashlib.sha256((bundle / filename).read_bytes()).hexdigest() == expected, "Bundle file hash mismatch"
    print("Verified approved overlay and source/runtime match", flush=True)
    install = [sys.executable, str(bundle / "deploy/install-ads-connector.py"), "--source-root", str(ROOT / "src"), "--bundle-root", str(bundle)]
    run(install)
    installed = run(install + ["--apply"], capture=True)
    installed_data = json.loads(installed.stdout)
    print(installed.stdout, flush=True)
    source_backup = Path(installed_data["backup"]) / "main.py"
    runtime_grants = r'''
import os,json
from sqlalchemy import text
from app import db
value=json.loads(os.getenv("SYSTEM_ADMIN_USERS","{}"))
admins=[str(k).strip().lower() for k,v in value.items() if k and v] if isinstance(value,dict) else [str(u["email"]).strip().lower() for u in value if isinstance(u,dict) and u.get("email") and u.get("password")]
stores={}
with db.engine.connect() as c:
    for store,key,raw in c.execute(text("SELECT store,key,value FROM app_settings WHERE key IN ('meta_ad_account','meta_oauth')")):
        if not store: continue
        label="irrakids" if store.strip().lower()=="nouralibas" else store.strip().lower()
        try: value=json.loads(raw)
        except Exception: continue
        rows=[value] if key=="meta_ad_account" else value.get("accounts",[])
        for row in rows:
            aid=str(row.get("id","")).removeprefix("act_")
            if aid.isdigit(): stores.setdefault(label,set()).add(aid)
grants={email:{"stores":{s:sorted(a) for s,a in stores.items()},"scopes":["ads:read","ads:analyze","ads:write","ads:monitor"]} for email in admins}
assert grants and stores
print(json.dumps(grants,separators=(",",":")))
'''
    grants = json.loads(output(["docker", "compose", "exec", "-T", "web", "python", "-c", runtime_grants]))
    settings = {"ADS_CONNECTOR_ENABLED": "1", "ADS_CONNECTOR_PUBLIC_URL": "https://pt.chattbase.site",
                "ADS_CONNECTOR_GRANTS": json.dumps(grants, separators=(",", ":")),
                "ADS_CONNECTOR_SCHEDULER_SECRET": secrets.token_urlsafe(40),
                "ADS_CONNECTOR_REDIRECT_URIS": '["https://chatgpt.com/connector_platform_oauth_redirect"]'}
    connector_env = RELEASE / "connector.env"
    connector_env.write_text("\n".join(k + "=" + v for k,v in settings.items()) + "\n")
    connector_env.chmod(0o600)
    context = RELEASE / "image"
    (context / "app").mkdir(parents=True)
    shutil.copy2(source_main, context / "app/main.py")
    shutil.copytree(ROOT / "src/backend/app/ads_connector", context / "app/ads_connector", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    base_alias = "product-testing-os:" + TAG + "-base"
    run(["docker", "tag", base_id, base_alias])
    (context / "Dockerfile").write_text("FROM " + base_alias + "\nCOPY app/main.py /app/app/main.py\nCOPY app/ads_connector /app/app/ads_connector\n")
    image = "product-testing-os:" + TAG
    run(["docker", "build", "--pull=false", "-t", image, str(context)])
    staged_env = {**os.environ, **settings, "IMAGE_TAG": TAG}
    command = ["docker", "compose", "run", "--rm", "--no-deps"]
    for key in settings:
        command += ["-e", key]
    command += ["-e", "WORKER_LOOPS=0", "-e", "HEALTH_INCIDENT_POLLER_S=0",
                "-v", str(RELEASE / "verify-ads-connector.py") + ":/tmp/verify-ads-connector.py:ro",
                "web", "python", "/tmp/verify-ads-connector.py"]
    print("Running staged PostgreSQL, OAuth and MCP acceptance", flush=True)
    try:
        staged = run(command, capture=True, env=staged_env)
    except subprocess.CalledProcessError as exc:
        (RELEASE / "staged-acceptance-failure.log").write_text((exc.stdout or "") + "\n" + (exc.stderr or ""))
        raise RuntimeError("Staged acceptance failed before the live swap; see the server release log") from None
    (RELEASE / "staged-acceptance.log").write_text(staged.stdout)
    print(staged.stdout, flush=True)
    # Recheck server-managed in-flight operations immediately before the swap.
    idle_probe = r'''
import os,json,requests
v=json.loads(os.getenv("SYSTEM_ADMIN_USERS","{}"))
if isinstance(v,dict): email,password=next(iter(v.items()))
else: u=next(u for u in v if u.get("email") and u.get("password")); email,password=u["email"],u["password"]
r=requests.post("http://127.0.0.1:8080/api/system-health/login",json={"email":email,"password":password},timeout=20).json()
t=r.get("data",r)["token"]
r=requests.get("http://127.0.0.1:8080/api/system-health/snapshot",headers={"Authorization":"Bearer "+t},timeout=35).json()
d=r.get("data",r)
active=d.get("pipelines",{}).get("inflight",[])
assert not active,"Active app jobs; wait for a safe deployment window"
print("No active tracked jobs")
'''
    for service in ("web", "worker"):
        run(["docker", "compose", "exec", "-T", service, "python", "-c", idle_probe])
    print("Preflight passed; enabling connector and replacing web/worker", flush=True)
    try:
        replace_settings(ROOT / "app.env", settings)
        replace_settings(ROOT / ".env", {"IMAGE_TAG": TAG})
        run(["docker", "compose", "up", "-d", "--no-deps", "--wait", "web", "worker"])
        import urllib.request
        request = urllib.request.Request("https://pt.chattbase.site/.well-known/oauth-protected-resource/ads-mcp", headers={"User-Agent": "AdsManagerConnectorRelease/1.0"})
        resource = json.load(urllib.request.urlopen(request, timeout=30))
        assert resource["resource"] == "https://pt.chattbase.site/ads-mcp"
    except Exception:
        shutil.copy2(RELEASE / "app.env.before", ROOT / "app.env")
        shutil.copy2(RELEASE / "env.before", ROOT / ".env")
        shutil.copy2(source_backup, source_main)
        run(["docker", "compose", "up", "-d", "--no-deps", "--wait", "web", "worker"])
        print("Release failed; restored previous runtime and source main.py", flush=True)
        raise
    tick = ROOT / "ads-connector-tick.sh"
    if tick.exists():
        shutil.copy2(tick, RELEASE / "ads-connector-tick.sh.before")
    shutil.copy2(bundle / "deploy/ads-connector-tick.sh", tick)
    tick.chmod(0o750)
    cron_line = "*/5 * * * * flock -n /opt/pto/.ads-connector-monitor.lock /opt/pto/ads-connector-tick.sh >/dev/null 2>&1 # ads-manager connector inbox"
    cron_text = old_cron.stdout
    if "# ads-manager connector inbox" not in cron_text:
        cron_text = cron_text.rstrip() + "\n\n" + cron_line + "\n"
        subprocess.run(["crontab", "-"], input=cron_text, text=True, check=True)
    record = {"at": datetime.now(timezone.utc).isoformat(), "tag": TAG, "base_image_id": base_id,
              "previous_image": original_image, "source_backup": str(source_backup), "archive_sha256": EXPECTED_ARCHIVE,
              "admin_count": len(grants), "granted_stores": {s: len(a) for g in grants.values() for s,a in g["stores"].items()},
              "connector": "https://pt.chattbase.site/ads-mcp", "inbox_schedule_minutes": 5,
              "chatgpt_connection": "pending_user_oauth", "ad_changes": False}
    (RELEASE / "release.json").write_text(json.dumps(record, indent=2))
    ledger_env = {**os.environ, "ADS_CONNECTOR_RELEASE_RECORD": json.dumps(record, separators=(",", ":"))}
    run(["docker", "compose", "exec", "-T", "-e", "ADS_CONNECTOR_RELEASE_RECORD", "web", "python", "-c",
         "import os,pathlib; p=pathlib.Path('/app/uploads/.deploy'); p.mkdir(parents=True,exist_ok=True); f=(p/'releases.jsonl').open('a'); f.write(os.environ['ADS_CONNECTOR_RELEASE_RECORD']+'\\n'); f.close()"], env=ledger_env)
    print(json.dumps({"status": "DEPLOYED", **record}, indent=2), flush=True)


if __name__ == "__main__":
    main()
