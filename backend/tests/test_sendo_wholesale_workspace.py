"""Shared vendor workspace routes keep Sendo records and commerce provider-scoped."""

import io
from decimal import Decimal
from uuid import UUID

from PIL import Image
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth_gate, sendo_wholesale, sendo_wholesale_media as media, sendo_wholesale_workspace as workspace


IDENTITY = {"merchant_id": 34, "vendor_id": 123, "merchant_name": "Demo Store", "vendor_name": "Demo Vendor"}
CUSTOMER = UUID("b094a66b-a22b-4988-a650-8ad150c522c6")
ORDER = UUID("b55e6ed7-c27b-4795-9209-9c31da8bd7cf")
PRODUCT = {"id": 7, "name": "Pack", "price": "200.00", "stock": 4, "sku": "ONE", "status": "active",
           "variants": [{"id": 7, "title": "Small", "sku": "S", "stock": 3, "price": "200.00", "units_per_pack": 10}]}
SNAPSHOT = {"id": str(ORDER), "order_name": "WH-123", "total": "600.00", "vendor_payment_status": "partially_paid",
            "amount_paid": "200.00", "order_status": "processing", "customer_id": str(CUSTOMER),
            "items": [{"variant_id": 7, "product_id": 7, "name": "Pack", "quantity": 3, "unit_price": "200.00"}]}


def workspace_client():
    app = FastAPI()
    app.add_middleware(auth_gate.AuthGateMiddleware)
    app.include_router(sendo_wholesale.router)
    app.include_router(workspace.router)
    app.include_router(media.router)
    return TestClient(app, headers={"Authorization": "Bearer vendor-test"})


def test_native_pack_is_distinct_from_the_base_sku():
    variant = workspace.catalog_product(PRODUCT)["variants"][0]
    assert (variant["id"], variant["pcs_per_crate"], variant["inventory_quantity"]) == (14, 10, 3)
    base = workspace.catalog_product({**PRODUCT, "variants": []})["variants"][0]
    assert base["id"] == 15
    order = workspace.order_view(SNAPSHOT)
    assert order["line_items"][0]["variant_id"] == variant["id"]
    assert Decimal(order["pending_amount"]) == Decimal("400.00")
    customers = [{"id": str(CUSTOMER), "name": "Test", "phone": "0612345678", "address": "Test", "city": "City"}]
    directory = workspace.customer_directory(customers, [order])
    assert directory["customers"][0]["total_paid"] == "200.00"
    assert directory["total_unpaid"] == "400.00"


def test_native_order_preserves_idempotency_key_and_native_snapshot(monkeypatch):
    calls = []

    async def native(method, path, token, **arguments):
        calls.append((method, path, token, arguments))
        return SNAPSHOT

    monkeypatch.setattr(workspace, "vendor_json", native)
    with workspace_client() as client:
        payload = {
            "request_id": str(ORDER), "customer_id": str(CUSTOMER), "customer_name": "Test",
            "customer_phone": "0612345678", "line_items": [{"product_id": 7, "variant_id": 14, "quantity": 3}],
        }
        response = client.post("/api/wholesale/sendo/workspace/orders", json=payload)
        assert response.status_code == 200, response.text
        assert response.json()["data"]["name"] == "WH-123"
        assert response.json()["data"]["payment_status"] == "partially_paid"
        assert calls[0][:3] == ("POST", "/orders", "vendor-test")
        native_payload = calls[0][3]["payload"]
        assert native_payload["request_id"] == str(ORDER)
        assert native_payload["items"] == [{"product_id": 7, "variant_id": 7, "quantity": 3}]
        assert client.get("/api/wholesale/sendo/workspace/order-history").status_code == 401


def test_owned_upload_validates_bytes_and_cannot_use_another_vendor(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "UPLOADS_DIR", str(tmp_path))
    monkeypatch.setattr(media, "media_origin", lambda: "https://portal.example")

    async def authenticated(token):
        return IDENTITY, token

    monkeypatch.setattr(media, "read_vendor_session", authenticated)
    with workspace_client() as client:
        url = "/api/wholesale/sendo/workspace/upload-image"
        assert client.post(url, files={"image": ("fake.jpg", b"<svg>bad</svg>", "image/jpeg")}).status_code == 422
        photo = io.BytesIO()
        Image.new("RGB", (10, 10), "orange").save(photo, "PNG")
        upload = client.post(url, files={"image": ("pack.png", photo.getvalue(), "image/png")})
        assert upload.status_code == 200
        supplied = upload.json()["data"]["url"]
        assert supplied.startswith("https://portal.example/uploads/sendo-wholesale-34-123-")
        assert media.owned_photo(IDENTITY, supplied).read_bytes().startswith(b"\xff\xd8")
        denied = client.post("/api/wholesale/sendo/workspace/generate-image",
                             json={"image_url": supplied.replace("-34-123-", "-34-124-")})
        assert denied.status_code == 422
        assert len(list(tmp_path.iterdir())) == 1


def test_catalog_pack_price_and_original_provider_branding():
    draft = media.native_draft(
        {"title": "Small pack", "description": "Boxed", "store_type": "general", "sale_price": 12.5,
         "compare_at_price": 14, "cog_price": 7, "size_groups": [{"label": "Small", "pcs_per_crate": 8, "crate_quantity": 5}]},
        "stable", [],
    )
    assert draft["sku"] == "WS-STABLE"
    assert draft["variants"][0]["price"] == "100.00"
    assert draft["variants"][0]["compare_at_price"] == "112.00"
    assert draft["variants"][0]["cost_per_unit"] == "7.00"
    assert draft["variants"][0]["inventory"] == 5
