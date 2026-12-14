from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db, meta_connection as oauth
from app.social_agent import meta, sendo_connection as connection


@pytest.fixture
def connected_flow(monkeypatch, tmp_path):
    engine = create_engine("sqlite:///"+str(tmp_path/"connection.db"))
    db.AppSetting.__table__.create(engine)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=engine))
    for key, value in {"OAUTH_STATE_SECRET": "test-secret", "META_APP_ID": "id", "META_APP_SECRET": "test-secret",
                       "BASE_URL": "https://app.example", "CONNECTION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
                       "META_PAGE_ID": "11", "META_ACCESS_TOKEN": "other-store"}.items():
        monkeypatch.setenv(key, value)
    for key in ("META_PAGE_ID_SENDO", "META_ACCESS_TOKEN_SENDO", "META_PAGE_ACCESS_TOKEN_SENDO", "META_INSTAGRAM_ACCOUNT_ID_SENDO"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(connection, "_get_admin", lambda request: {"email": "admin"})
    monkeypatch.setattr(oauth, "exchange_code", lambda code: {"access_token": "temporary-user", "expires_in": 3600})
    account = {"id": "22", "tasks": ["CREATE_CONTENT"], "access_token": "selected-page-token",
               "instagram_business_account": {"id": connection.INSTAGRAM_ID, "username": "sendolivraison"}}
    pages = [account]
    permissions = list(connection.SCOPES)

    def graph(token, path, params):
        if path == "me/permissions":
            return {"data": [{"status": "granted", "permission": p} for p in permissions]}
        if path == "me/accounts":
            if not params.get("after"):
                return {"data": [], "paging": {"next": "unused", "cursors": {"after": "2"}}}
            return {"data": pages}
        assert path == account["id"] and token == "selected-page-token"
        return {"id": account["id"], "instagram_business_account": account["instagram_business_account"]}

    monkeypatch.setattr(connection, "_graph", graph)
    yield pages, permissions
    engine.dispose()


def start(username="@SendoLivraison"):
    url = connection.start(None, connection.ConnectBody(username=username))["data"]["url"]
    query = parse_qs(urlsplit(url).query)
    assert set(query["scope"][0].split(",")) == set(connection.SCOPES)
    assert query["redirect_uri"] == ["https://app.example/api/connections/meta/callback"]
    return query["state"][0]


def test_selected_page_stored_encrypted_and_state_consumed(connected_flow):
    state = start()
    assert oauth.callback("code", state).headers["location"].endswith("instagram=connected")
    assert oauth.callback("code", state).headers["location"].endswith("instagram=failed")
    with db.SessionLocal() as s:
        value=s.get(db.AppSetting, "sendo|sendo_instagram_grant").value
        assert "selected-page-token" not in value and "temporary-user" not in value
    assert meta._credentials("sendo")["token"] == "selected-page-token"
    assert connection.account_status() == {"ready": True, "id": connection.INSTAGRAM_ID, "username": "sendolivraison", "page_id": "22"}
    assert db.get_app_setting("sendo", "meta_oauth") is None


@pytest.mark.parametrize("case,result", [("wrong_handle","account_mismatch"),("duplicate","account_mismatch"),
                                          ("other_store","account_mismatch"),("scope","permissions"),("tasks","permissions")])
def test_unsafe_selection_cannot_replace_connected_grant(connected_flow,case,result):
    pages,permissions=connected_flow
    assert oauth.callback("code",start()).headers["location"].endswith("instagram=connected")
    before=db.get_app_setting("sendo",connection.GRANT)
    if case=="duplicate": pages.append(dict(pages[0]))
    elif case=="scope": permissions.remove("instagram_content_publish")
    elif case=="tasks": pages[0]["tasks"]=["ANALYZE"]
    elif case=="wrong_handle": pages[0]["instagram_business_account"]["username"]="unrelated"
    elif case=="other_store": pages[0]["id"]="11"
    assert oauth.callback("code",start()).headers["location"].endswith("instagram="+result)
    assert db.get_app_setting("sendo",connection.GRANT)==before


def test_denied_superseded_tampered_and_expired_state(connected_flow):
    superseded=start()
    current=start()
    assert oauth.callback("code",superseded).headers["location"].endswith("instagram=failed")
    assert oauth.callback("code",current+"x")=={"error":"invalid_or_expired_state"}
    expired=oauth._encode_state({**oauth._decode_state(current),"exp":0})
    assert oauth.callback("code",expired)=={"error":"invalid_or_expired_state"}
    assert oauth.callback("",current,error="access_denied").headers["location"].endswith("instagram=denied")
    assert connection.account_status()["ready"] is False


def test_admin_and_explicit_store_identity(connected_flow,monkeypatch):
    with pytest.raises(HTTPException) as exc:
        start("@differentbrand")
    assert exc.value.status_code==422
    connected_flow[0][0]["instagram_business_account"]["id"]="444"
    assert oauth.callback("code", start()).headers["location"].endswith("instagram=account_mismatch")
    monkeypatch.setattr(connection,"_get_admin",lambda request: None)
    with pytest.raises(HTTPException) as exc:
        start()
    assert exc.value.status_code==401
    with pytest.raises(RuntimeError): meta._credentials("sendo")
    monkeypatch.setenv("META_PAGE_ID_SENDO","11")
    monkeypatch.setenv("META_INSTAGRAM_ACCOUNT_ID_SENDO",connection.INSTAGRAM_ID)
    monkeypatch.setenv("META_ACCESS_TOKEN_SENDO","different")
    assert connection.account_status()["ready"] is False
