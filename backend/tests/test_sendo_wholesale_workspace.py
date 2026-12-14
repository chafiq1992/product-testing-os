"""Shared vendor workspace routes keep Sendo records and commerce provider-scoped."""

import base64
import io
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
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


def test_product_creation_uses_openai_generated_media(monkeypatch, tmp_path):
    from app.integrations.sendo_openai_media import IMAGE_MODEL, LISTING_MODEL

    monkeypatch.setattr(media, "UPLOADS_DIR", str(tmp_path))
    monkeypatch.setattr(media, "media_origin", lambda: "https://portal.example")
    generated = []
    catalog_writes = []
    target = io.BytesIO()
    Image.new("RGB", (24, 24), "blue").save(target, "PNG")

    async def authenticated(token):
        return IDENTITY, token

    async def vendor_json(method, path, token, *, payload):
        assert (method, path, token) == ("POST", "/products/catalog", "vendor-test")
        catalog_writes.append(payload)
        return {**PRODUCT, "name": payload["title"], "images": payload["images"]}

    def image_model(content):
        assert content.startswith(b"\xff\xd8")
        generated.append(content)
        return target.getvalue()

    monkeypatch.setattr(media, "read_vendor_session", authenticated)
    monkeypatch.setattr(media, "vendor_json", vendor_json)
    monkeypatch.setattr(media, "generate_catalog_image", image_model)
    monkeypatch.setattr(media, "analyze_listing", lambda photo, category: product_listing())
    with workspace_client() as client:
        endpoint = "/api/wholesale/sendo/workspace"
        source = io.BytesIO()
        Image.new("RGB", (20, 20), "orange").save(source, "JPEG")
        upload = client.post(endpoint + "/upload-image", files={"image": ("orange.jpg", source.getvalue(), "image/jpeg")})
        assert upload.status_code == 200
        source_url = upload.json()["data"]["url"]
        analysis = client.post(endpoint + "/analyze-image", json={"image_url": source_url})
        assert analysis.json()["data"]["description"] == "Orange product"
        assert analysis.json()["model"] == LISTING_MODEL
        payload = {
            "request_id": str(ORDER), "image_url": source_url, "title": "Pack", "description": "Orange product",
            "store_type": "general", "sale_price": 12.50,
            "size_groups": [{"label": "One size", "pcs_per_crate": 8, "crate_quantity": 5}],
        }
        saved = client.post(endpoint + "/products", json=payload)
        assert saved.status_code == 200, saved.text
        public_image = catalog_writes[0]["images"][0]["url"]
        assert public_image != source_url
        assert media.owned_photo(IDENTITY, public_image).read_bytes().startswith(b"\xff\xd8")
        preview = client.post(endpoint + "/generate-image", json={"image_url": source_url})
        assert preview.json()["data"] == {"url": public_image, "model": IMAGE_MODEL}
        assert len(generated) == 1
        assert catalog_writes[0]["variants"][0]["inventory"] == 5

        def model_unavailable(_content):
            raise RuntimeError("Temporary provider failure")

        other = io.BytesIO()
        Image.new("RGB", (20, 20), "green").save(other, "JPEG")
        other_url = client.post(endpoint + "/upload-image", files={
            "image": ("green.jpg", other.getvalue(), "image/jpeg"),
        }).json()["data"]["url"]
        monkeypatch.setattr(media, "generate_catalog_image", model_unavailable)
        failed = client.post(endpoint + "/products", json={**payload, "image_url": other_url})
        assert failed.status_code == 502
        assert len(catalog_writes) == 1


def product_listing():
    from app.integrations.sendo_openai_media import Listing

    return Listing(
        title="Pack", description="Orange product", product_type="",
        segment=None, season=None, collection="", tags=[], colors=["Orange"],
    )


def test_openai_uses_requested_models_and_edit_settings(monkeypatch):
    from app.integrations import sendo_openai_media as openai_media

    client_factory = MagicMock()
    client = client_factory.return_value.__enter__.return_value
    listing = product_listing()
    client.responses.parse.return_value = SimpleNamespace(status="completed", output_parsed=listing)
    client.images.edit.return_value = SimpleNamespace(
        data=[SimpleNamespace(b64_json=base64.b64encode(b"edited").decode("ascii"))],
    )
    monkeypatch.setattr(openai_media, "OpenAI", client_factory)

    assert openai_media.analyze_listing(b"original", "general") == listing
    analysis = client.responses.parse.call_args.kwargs
    assert analysis["model"] == "gpt-6.2-sol"
    assert analysis["reasoning"] == {"effort": "medium"}
    assert analysis["text_format"] is openai_media.Listing
    assert analysis["store"] is False
    assert analysis["input"][0]["content"][1]["image_url"] == "data:image/jpeg;base64,b3JpZ2luYWw="

    assert openai_media.generate_catalog_image(b"original") == b"edited"
    image = client.images.edit.call_args.kwargs
    assert image["model"] == "gpt-image-2.6-flare"
    assert image["image"] == [("product.jpg", b"original", "image/jpeg")]
    assert (image["quality"], image["size"], image["output_format"], image["n"]) == ("low", "1024x1024", "jpeg", 1)
