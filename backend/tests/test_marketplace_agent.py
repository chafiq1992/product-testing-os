import hashlib
import hmac
import json
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.marketplace_agent import chattbase_client, repository as repo, routes, service


@pytest.fixture
def mp_agent_client(monkeypatch):
    # Ensure deterministic copy generation without hitting external OpenAI
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("SOCIAL_AGENT_OPENAI_API_KEY", raising=False)

    # Admin auth helper mock
    monkeypatch.setattr(routes, "_get_admin", lambda req: None if req.headers.get("x-test-auth") == "none" else {"sub": "admin@irrakids.ma"})

    # Sample Shopify catalog
    sample_products = [
        {
            "id": "gid://shopify/Product/7771",
            "title": "Pyjama Enfant Coton Bio",
            "handle": "pyjama-enfant-coton",
            "status": "ACTIVE",
            "inventory": 34,
            "product_type": "Pyjama",
            "vendor": "Irrakids",
            "tags": ["pyjama", "enfant"],
            "description": "Pyjama confortable en coton bio pour enfants.",
            "url": "https://irrakids.com/products/pyjama-enfant-coton",
            "price": 179.0,
            "compare_at_price": 220.0,
            "discount_percent": 19,
            "currency": "MAD",
            "images": [{"url": "https://cdn.shopify.com/pyjama-1.jpg", "alt": "Pyjama"}],
            "videos": [],
            "variants": [
                {"id": "v1", "title": "2 ans", "price": "179.00", "inventory_quantity": 10, "available_for_sale": True},
                {"id": "v2", "title": "4 ans", "price": "179.00", "inventory_quantity": 12, "available_for_sale": True},
            ],
        },
        {
            "id": "gid://shopify/Product/7772",
            "title": "Baskets Enfant Confort",
            "handle": "baskets-enfant-confort",
            "status": "ACTIVE",
            "inventory": 20,
            "product_type": "Shoes",
            "vendor": "Irrakids",
            "tags": ["shoes"],
            "description": "Baskets légères pour tous les jours.",
            "url": "https://irrakids.com/products/baskets-enfant-confort",
            "price": 249.0,
            "compare_at_price": None,
            "discount_percent": 0,
            "currency": "MAD",
            "images": [{"url": "https://cdn.shopify.com/baskets-1.jpg", "alt": "Baskets"}],
            "videos": [],
            "variants": [
                {"id": "v3", "title": "28", "price": "249.00", "inventory_quantity": 8, "available_for_sale": True},
            ],
        },
    ]
    monkeypatch.setattr(service.social_shopify, "list_active_products", lambda store, first=80: sample_products)

    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        yield client


def test_marketplace_agent_auth_config_and_secret_redaction(mp_agent_client):
    client = mp_agent_client
    assert client.get("/api/marketplace-agent/dashboard?store=test_mp_store", headers={"x-test-auth": "none"}).status_code == 401

    saved = client.put(
        "/api/marketplace-agent/config",
        json={
            "store": "test_mp_store",
            "patch": {
                "enabled": True,
                "default_city": "Rabat",
                "chattbase_base_url": "https://app.chattbase.site/",
                "chattbase_agent_key": "mpa_super_secret_123",
                "chattbase_webhook_secret": "whsec_secret_456",
            },
        },
    )
    assert saved.status_code == 200
    body = saved.json()["data"]
    assert body["default_city"] == "Rabat"
    assert body["chattbase_base_url"] == "https://app.chattbase.site"
    assert body["has_chattbase_agent_key"] is True
    assert body["has_chattbase_webhook_secret"] is True
    # Secrets must never be echoed back in API responses
    assert "mpa_super_secret_123" not in saved.text
    assert "whsec_secret_456" not in saved.text


def test_marketplace_agent_draft_queue_and_signed_webhook_publish(mp_agent_client, monkeypatch):
    client = mp_agent_client
    store = "test_mp_flow"

    client.put(
        "/api/marketplace-agent/config",
        json={
            "store": store,
            "patch": {
                "enabled": True,
                "copy_language": "darija",
                "chattbase_base_url": "https://app.chattbase.site",
                "chattbase_agent_key": "mpa_key_flow",
                "chattbase_webhook_secret": "whsec_flow",
            },
        },
    )

    # Draft from Shopify catalog
    gen = client.post("/api/marketplace-agent/listings/generate", json={"store": store, "product_id": "gid://shopify/Product/7771"})
    assert gen.status_code == 200
    listing = gen.json()["data"]
    assert listing["status"] == "draft"
    assert listing["price_mad"] == 179.0
    assert "2 ans" in listing["description"]
    assert listing["publish_mode"] == "assisted"

    # Push to Chattbase Bridge
    pushed_mock = MagicMock(return_value={"id": "mpl_remote_99", "status": "queued"})
    monkeypatch.setattr(chattbase_client, "push_listing", pushed_mock)
    queued = client.post(
        f"/api/marketplace-agent/listings/{listing['id']}/queue",
        json={"store": store, "target_profile_id": "mp_seller_1", "publish_mode": "assisted"},
    )
    assert queued.status_code == 200
    assert queued.json()["data"]["status"] == "queued"
    assert queued.json()["data"]["chattbase_listing_id"] == "mpl_remote_99"
    assert pushed_mock.call_count == 1

    # Unsigned webhook is rejected when webhook secret is configured
    webhook_payload = {
        "event": "marketplace.listing.published",
        "workspace": store,
        "data": {
            "id": "mpl_remote_99",
            "external_ref": listing["id"],
            "status": "published",
            "fb_listing_id": "fb_999111",
            "fb_listing_url": "https://www.facebook.com/marketplace/item/999111",
        },
    }
    raw = json.dumps(webhook_payload).encode("utf-8")
    assert client.post(f"/api/marketplace-agent/webhook/{store}", content=raw, headers={"x-chattbase-signature-256": "sha256=bad"}).status_code == 403

    # Signed webhook updates the local listing to published with its live Marketplace URL
    sig = "sha256=" + hmac.new(b"whsec_flow", raw, hashlib.sha256).hexdigest()
    ok = client.post(f"/api/marketplace-agent/webhook/{store}", content=raw, headers={"x-chattbase-signature-256": sig})
    assert ok.status_code == 200

    updated = repo.get_listing(store, listing["id"])
    assert updated["status"] == "published"
    assert updated["fb_listing_url"] == "https://www.facebook.com/marketplace/item/999111"
