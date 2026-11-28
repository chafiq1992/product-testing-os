from collections import defaultdict
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.websockets import WebSocketDisconnect

from app import auth_gate, chat, customer_accounts, db, sendo_wholesale


SENDO = {"X-Chat-Provider": "sendo"}
FIRST = "sendo-vendor:20:41"
SECOND = "sendo-vendor:21:42"


@pytest.fixture
def portal(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'sendo-chat.db'}", connect_args={"check_same_thread": False})
    tables = [db.AppSetting.__table__, chat.ChatAccount.__table__, chat.ChatMessage.__table__, *customer_accounts.TABLES]
    db.Base.metadata.create_all(engine, tables=tables)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(engine, expire_on_commit=False))
    monkeypatch.setenv("PTO_AUTH_GATE", "on")
    monkeypatch.setenv("PRODUCT_TESTING_AUTH_SECRET", "sendo-chat-tests")

    grants = {
        "sample-first-token": {"merchant_id": 20, "vendor_id": 41, "vendor_name": "Sam", "merchant_name": "North"},
        "sample-second-token": {"merchant_id": 21, "vendor_id": 42, "vendor_name": "Sam", "merchant_name": "South"},
    }
    first_product = {
        "id": 120, "name": "Cotton shirt", "sku": "SHIRT", "description": "Cotton\n<script>example</script>",
        "price": "39.00", "stock": 3, "status": "active", "images": [{"url": "https://images.example.test/shirt.jpg"}],
    }

    async def send(method, path, token, **kwargs):
        if path == "/shopper/grant":
            raise HTTPException(404, "Shopper bridge not installed")
        assert method == "GET"
        identity = grants.get(token)
        if identity is None:
            raise HTTPException(401, "Wholesale access revoked")
        if path == "/session":
            return identity
        products = [first_product] if identity["vendor_id"] == 41 else []
        if path == "/products":
            return {"items": products, "has_more": False}
        if path == "/products/120" and products:
            return products[0]
        raise HTTPException(404, "Product not found")

    async def noop(*args, **kwargs):
        pass

    monkeypatch.setattr(sendo_wholesale, "vendor_json", send)
    monkeypatch.setattr(chat, "ensure_pubsub", noop)
    monkeypatch.setattr(chat, "_publish", noop)
    monkeypatch.setattr(chat.manager, "connections", defaultdict(set))
    monkeypatch.setattr(auth_gate, "_vendor_resolver", lambda name: (
        {"password_hash": "test-hash", "account_id": "legacy", "chat_id": "vendor:legacy"}
        if name == "legacy" else None
    ))

    app = FastAPI()
    app.add_middleware(auth_gate.AuthGateMiddleware)
    app.include_router(customer_accounts.router)
    app.include_router(chat.router)

    @app.get("/api/chat/catalog")
    @app.get("/api/wholesale/vendors/legacy/orders")
    def legacy():
        return {"data": []}

    with TestClient(app) as first, TestClient(app) as second, TestClient(app) as customer:
        first.cookies.set(sendo_wholesale.SENDO_VENDOR_COOKIE, "sample-first-token")
        second.cookies.set(sendo_wholesale.SENDO_VENDOR_COOKIE, "sample-second-token")
        yield SimpleNamespace(first=first, second=second, customer=customer, grants=grants)
    engine.dispose()


def invite_customer(vendor, customer, *, chat_only=True, phone="0612345678"):
    invitation = vendor.post("/api/customers/merchant/sendo/invites")
    assert invitation.status_code == 200, invitation.text
    data = invitation.json()["data"]
    assert data["merchant"].get("chat_only", False) is chat_only
    signed_up = customer.post("/api/customers/register", json={
        "phone": phone, "name": "Customer", "password": "customer-test",
        "password_confirm": "customer-test", "invite": data["invite"],
    })
    assert signed_up.status_code == 200, signed_up.text
    return signed_up.json()["data"]["chat_id"], data["merchant"]


def test_provider_uses_only_the_explicit_upstream_vendor_and_blocks_spoofing(portal):
    first = portal.first
    first.cookies.set(auth_gate.VENDOR_COOKIE, auth_gate.issue_vendor_token(
        "legacy", "test-hash", account_id="legacy", chat_id="vendor:legacy",
    ))
    url = "/api/chat/conversations"
    assert first.get(url, params={"me": "vendor:legacy"}).status_code == 200
    assert first.get(url, params={"me": FIRST}).status_code == 403
    assert first.get(url, params={"me": "vendor:legacy"}, headers=SENDO).status_code == 403
    assert first.get(url, params={"me": FIRST}, headers=SENDO).status_code == 200
    assert first.post("/api/chat/register", json={"id": SECOND}, headers=SENDO).status_code == 403
    spoofed_name = first.post("/api/chat/register", json={"id": FIRST, "name": "Other"}, headers=SENDO)
    assert spoofed_name.json()["data"]["name"] == "Sam"
    assert first.get("/api/chat/catalog", params={"vendor": "legacy"}, headers=SENDO).status_code == 403
    assert portal.second.get("/api/wholesale/vendors/legacy/orders").status_code == 401
    with pytest.raises(WebSocketDisconnect) as exc:
        with first.websocket_connect(f"/api/chat/ws/{SECOND}?provider=sendo"):
            pass
    assert exc.value.code == 4403


def test_customer_invitation_and_conversations_stay_link_scoped(portal):
    customer_id, merchant = invite_customer(portal.first, portal.customer)
    assert merchant["chat_id"] == FIRST
    assert portal.second.get("/api/chat/search", params={"me": SECOND}, headers=SENDO).json() == {"data": []}
    assert portal.customer.post("/api/chat/send", json={
        "sender": customer_id, "recipient": SECOND, "text": "Not linked",
    }).status_code == 403
    assert portal.second.post("/api/chat/send", json={
        "sender": SECOND, "recipient": customer_id, "text": "Not linked",
    }, headers=SENDO).status_code == 403
    sent = portal.customer.post("/api/chat/send", json={
        "sender": customer_id, "recipient": FIRST, "text": "Do you have size M?",
    })
    assert sent.status_code == 200
    inbox = portal.first.get("/api/chat/conversations", params={"me": FIRST}, headers=SENDO).json()["data"]
    assert inbox[0]["peer"]["id"] == customer_id
    assert inbox[0]["last_message"]["text"] == "Do you have size M?"
    assert portal.first.post("/api/chat/send", json={
        "sender": FIRST, "recipient": customer_id, "text": "Yes, we do.",
    }, headers=SENDO).status_code == 200
    assert portal.customer.get(f"/api/customers/merchants/{merchant['ref']}/catalog").status_code == 404
    assert portal.customer.post("/api/customers/orders", json={
        "request_id": str(uuid4()), "merchant_ref": merchant["ref"],
        "line_items": [{"product_id": "120", "quantity": 1}],
    }).status_code == 404


def test_native_catalog_uses_the_acting_vendor_and_escapes_description(portal):
    path = "/api/chat/sendo/catalog"
    assert portal.first.get(path, params={"vendor": SECOND}, headers=SENDO).status_code == 403
    result = portal.first.get(path, params={"vendor": FIRST}, headers=SENDO)
    assert result.status_code == 200
    product = result.json()["data"]["products"][0]
    assert product["title"] == "Cotton shirt"
    assert product["description_html"] == "Cotton<br>&lt;script&gt;example&lt;/script&gt;"
    assert product["image"] == "https://images.example.test/shirt.jpg"
    assert portal.first.get(path + "/product", params={"vendor": FIRST, "id": 120}, headers=SENDO).status_code == 200
    assert portal.second.get(path + "/product", params={"vendor": SECOND, "id": 120}, headers=SENDO).status_code == 404


def test_revoked_native_session_loses_http_websocket_and_invitation_access(portal):
    with portal.first.websocket_connect(f"/api/chat/ws/{FIRST}?provider=sendo") as connection:
        portal.grants.pop("sample-first-token")
        connection.send_json({"type": "ping"})
        with pytest.raises(WebSocketDisconnect) as exc:
            while True:
                connection.receive_json()
        assert exc.value.code == 4401
    assert portal.first.get("/api/chat/conversations", params={"me": FIRST}, headers=SENDO).status_code == 401
    assert portal.first.post("/api/customers/merchant/sendo/invites").status_code == 401


def test_private_native_attachment_visible_only_to_owner_and_linked_recipient(portal):
    customer_id, _ = invite_customer(portal.first, portal.customer)
    upload = portal.first.post("/api/chat/upload", headers=SENDO, files={"file": ("order details #1.txt", b"order details")})
    attachment = upload.json()["data"]
    assert attachment["name"] == "order details #1.txt"
    media = attachment["url"]
    assert portal.first.get(media + "?provider=sendo").content == b"order details"
    assert portal.second.get(media + "?provider=sendo").status_code == 403
    assert portal.customer.get(media).status_code == 403
    sent = portal.first.post("/api/chat/send", headers=SENDO, json={
        "sender": FIRST, "recipient": customer_id, "type": "file", "media_url": media,
    })
    assert sent.status_code == 200
    assert portal.customer.get(media).content == b"order details"
    assert portal.first.post("/api/chat/register", headers={**SENDO, "Origin": "https://other.test"},
        json={"id": FIRST}).status_code == 403


def test_shopper_invitation_recovers_access_and_retries_the_same_order(portal, monkeypatch):
    original = sendo_wholesale.vendor_json
    active_grant = {"token": "shopper-token-first"}
    native_orders = {}
    shopper_id = None
    ordered = {"id": str(uuid4()), "name": "WH-buyer", "total_price": "20.00", "payment_status": "pending"}
    product = {"id": "120", "title": "Shirt", "collection_ids": ["Clothes"], "price_min": "10.00",
        "variants": [{"id": "p:120", "title": "Default", "price": "10.00", "available": 2}],
        "cost_per_unit": "5.00"}

    async def send(method, path, token, *, params=None, payload=None):
        if (method, path) == ("POST", "/shopper/grant"):
            if token == "sample-first-token":
                return {"token": active_grant["token"], "expires_in": 100}
            return await original(method, path, token)
        if not path.startswith("/shopper/"):
            return await original(method, path, token)
        if token != active_grant["token"]:
            raise HTTPException(401, "Inactive shopper grant")
        if path == "/shopper/products":
            return {"items": [product], "has_more": False}
        if path == "/shopper/orders":
            assert payload["shopper_id"] == shopper_id
            assert payload["customer"]["phone"] == "+212612345678"
            assert payload["items"] == [{"product_id": 120, "variant_id": None, "quantity": 2}]
            assert {"amount_paid", "payment_note"}.isdisjoint(payload)
            if payload["expected_total"] != "20.00":
                raise HTTPException(422, "price_changed")
            if payload["request_id"] not in native_orders:
                native_orders[payload["request_id"]] = ordered
                raise HTTPException(504, "Connection interrupted after the checkout committed")
            return native_orders[payload["request_id"]]
        if path == f"/shopper/orders/{ordered['id']}":
            assert params == [("shopper_id", shopper_id)]
            return {**ordered, "order_status": "processing"}
        raise AssertionError(path)

    monkeypatch.setattr(sendo_wholesale, "vendor_json", send)
    chat_id, merchant = invite_customer(portal.first, portal.customer, chat_only=False)
    shopper_id = chat_id.removeprefix("customer:")
    assert merchant["requires_delivery"] is True
    with db.SessionLocal() as session:
        row = session.get(customer_accounts.CustomerPortalConfig, "sendo-shopper-grant:20:41")
        assert row is not None and active_grant["token"] not in row.value

    path = f"/api/customers/merchants/{merchant['ref']}/catalog"
    catalog = portal.customer.get(path)
    assert catalog.status_code == 200, catalog.text
    assert catalog.json()["data"]["products"][0]["title"] == "Shirt"
    assert "cost_per_unit" not in catalog.text
    invite_customer(portal.second, portal.second, phone="0622222222")
    assert portal.second.get(path).status_code == 404

    order = {"request_id": str(uuid4()), "merchant_ref": merchant["ref"], "expected_total": "20.00",
        "address": {"address1": "Test street", "city": "Rabat"},
        "line_items": [{"product_id": "120", "variant_id": "p:120", "quantity": 2}]}
    stale = portal.customer.post("/api/customers/orders", json={**order, "request_id": str(uuid4()), "expected_total": "1.00"})
    assert stale.status_code == 422 and stale.json()["detail"]["error"] == "price_changed"
    assert not native_orders

    assert portal.customer.post("/api/customers/orders", json=order).status_code == 409
    active_grant["token"] = "shopper-token-renewed"
    paused = portal.customer.get(path)
    assert paused.status_code == 503 and paused.json()["detail"]["error"] == "shopper_access_needs_refresh"
    pending = portal.customer.post("/api/customers/orders", json=order)
    assert pending.status_code == 503 and pending.json()["detail"]["error"] == "shopper_access_needs_refresh"
    refreshed = portal.first.post("/api/customers/merchant/sendo/invites")
    assert refreshed.json()["data"]["merchant"]["ref"] == merchant["ref"]
    assert portal.customer.get(path).status_code == 200
    replay = portal.customer.post("/api/customers/orders", json=order)
    assert replay.status_code == 200, replay.text
    assert replay.json()["data"]["name"] == "WH-buyer" and len(native_orders) == 1
    history = portal.customer.get("/api/customers/orders").json()["data"]
    saved = next(row for row in history if row["name"] == "WH-buyer")
    assert saved["status"] == "processing" and saved["payment_status"] == "pending"
