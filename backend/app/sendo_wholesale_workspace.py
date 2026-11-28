"""Adapt native Sendo Store records to the shared wholesale screens."""

import asyncio
import os
import re
from collections import defaultdict
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import quote, urljoin
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from app.sendo_wholesale import fetch_vendor_records, vendor_bearer, vendor_json


router = APIRouter(prefix="/api/wholesale/sendo/workspace", tags=["sendo-wholesale"])
SendoToken = Annotated[str, Depends(vendor_bearer)]
CatalogID = Annotated[int, Path(gt=0, le=(2**53 - 2))]
WorkspaceRecord = Literal["products", "customers", "orders"]


async def vendor_rows(token: str, resource: WorkspaceRecord) -> list[dict]:
    rows = []
    for offset in range(0, 1_000_001, 100):
        page = await fetch_vendor_records(token, resource, params=[("limit", "100"), ("offset", str(offset))])
        chunk = page.get("items")
        if not isinstance(chunk, list) or len(chunk) > 100 or (not chunk and page.get("has_more")):
            raise HTTPException(502, "Could not load the vendor directory")
        rows.extend(chunk)
        if not page.get("has_more"):
            return rows
    raise HTTPException(422, "The directory exceeds the supported size")


def catalog_product(row: dict) -> dict:
    origin = os.getenv("SENDO_WHOLESALE_API_ORIGIN") or os.getenv("SENDO_DELIVERY_URL") or "https://sendo.delivery"
    images = [{**image, "src": urljoin(origin.rstrip("/") + "/", image["url"])} for image in row.get("images", [])]
    pack = row.get("units_per_pack") or 1
    variants = [
        {
            **variant, "id": 2 * variant["id"], "product_id": row["id"],
            "inventory_quantity": variant["stock"],
            "pcs_per_crate": variant.get("units_per_pack") or pack,
            "cog_price": variant.get("cost_per_unit"),
        }
        for variant in row.get("variants", [])
    ] or [{
        "id": 2 * row["id"] + 1, "product_id": row["id"], "title": "Default", "sku": row["sku"],
        "price": row["price"], "inventory_quantity": row["stock"], "pcs_per_crate": pack,
    }]
    tags = row.get("tags") or []
    return {
        **row, "title": row["name"], "images": images, "image": images[0] if images else None,
        "tags": ", ".join(tags), "variants": variants,
    }


def order_view(row: dict) -> dict:
    status = row.get("vendor_payment_status") or ("paid" if row.get("payment_status") == "paid" else "unpaid")
    workflow = row.get("order_status") or ("fulfilled" if row.get("fulfillment_status") == "fulfilled" else "new")
    items = [
        {
            **item, "title": item["name"], "price": item["unit_price"],
            "variant_id": 2 * item["variant_id"] if item.get("variant_id") else 2 * item["product_id"] + 1,
        }
        for item in row.get("items", [])
    ]
    total = Decimal(row["total"])
    received = Decimal(row.get("amount_paid") or (row["total"] if status == "paid" else "0"))
    return {
        **row, "name": row["order_name"], "total_price": row["total"], "payment_status": status,
        "order_status": workflow, "line_items": items, "units": sum(item["quantity"] for item in items),
        "amount_paid": str(received), "pending_amount": str(max(Decimal(0), total - received)),
        "cancelled_at": row.get("cancelled_at"), "is_cancelled": workflow == "cancelled" or row.get("is_cancelled", False),
    }


def phone_key(value: str) -> str:
    digits = re.sub(r"\D", "", value)
    if len(digits) == 10 and digits.startswith("0"):
        return "212" + digits[1:]
    return digits


def customer_directory(customers: list[dict], orders: list[dict]) -> dict:
    by_customer = defaultdict(list)
    for row in orders:
        if not row["is_cancelled"] and row.get("customer_id"):
            by_customer[row["customer_id"]].append(row)

    directory = []
    for customer in customers:
        owned_orders = by_customer[customer["id"]]
        unpaid = sum((Decimal(order["pending_amount"]) for order in owned_orders), Decimal(0))
        paid = sum((Decimal(order["amount_paid"]) for order in owned_orders), Decimal(0))
        total = unpaid + paid
        directory.append({
            **customer, "key": customer["id"], "customer_id": customer["id"], "customer_name": customer["name"],
            "customer_phone": customer["phone"], "customer_phone_normalized": phone_key(customer["phone"]),
            "customer_address1": customer["address"], "customer_city": customer["city"],
            "orders": owned_orders, "order_count": len(owned_orders), "total_orders": len(owned_orders),
            "total_spent": str(total), "total_amount": str(total), "total_paid": str(paid), "total_unpaid": str(unpaid),
        })
    return {"customers": directory, "total_unpaid": str(sum(
        (Decimal(customer["total_unpaid"]) for customer in directory), Decimal(0),
    ))}


def orders_summary(orders: list[dict]) -> dict:
    active = [order for order in orders if not order["is_cancelled"]]
    return {
        "all_orders": orders, "recent_orders": active[:10], "total_orders": len(active),
        "total_units_sold": sum(order["units"] for order in active),
        "total_revenue": float(sum((Decimal(order["total_price"]) for order in active), Decimal(0))),
    }


@router.get("/products")
async def list_catalog(token: SendoToken, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"data": [catalog_product(row) for row in await vendor_rows(token, "products")]}


@router.get("/orders")
async def list_orders(token: SendoToken, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"data": orders_summary([order_view(row) for row in await vendor_rows(token, "orders")])}


@router.get("/customers")
async def list_customers(token: SendoToken, response: Response):
    response.headers["Cache-Control"] = "no-store"
    customers, orders = await asyncio.gather(vendor_rows(token, "customers"), vendor_rows(token, "orders"))
    return {"data": customer_directory(customers, [order_view(row) for row in orders])}


@router.get("/payouts")
async def list_payouts(token: SendoToken, response: Response, offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0):
    response.headers["Cache-Control"] = "no-store"
    data = await vendor_json("GET", "/payouts", token, params=[("limit", "25"), ("offset", str(offset))])
    return {"data": data}


class StockInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: int = Field(strict=True, ge=0, le=1_000_000_000)


@router.patch("/products/{product_id}/variants/{variant_id}/inventory")
async def update_stock(product_id: CatalogID, variant_id: CatalogID, payload: StockInput, token: SendoToken):
    if variant_id % 2 and (variant_id - 1) // 2 != product_id:
        raise HTTPException(404, "Variant not available")
    data = await vendor_json("PATCH", f"/products/{product_id}/inventory", token, payload={
        "variant_id": variant_id // 2 if variant_id % 2 == 0 else None, "quantity": payload.quantity,
    })
    return {"data": data}


class LineInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_id: int | None = Field(None, strict=True, ge=1, le=2**52 - 1)
    variant_id: int = Field(strict=True, ge=2, le=2**53 - 2)
    quantity: int = Field(strict=True, ge=1, le=1_000_000_000)


class WorkspaceOrder(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    customer_id: UUID | None = None
    customer_name: str = Field(min_length=1, max_length=255)
    customer_phone: str = Field(min_length=6, max_length=40)
    customer_address1: str = Field("", max_length=2000)
    customer_city: str = Field("", max_length=100)
    customer_province: str = Field("", max_length=100)
    customer_zip: str = Field("", max_length=32)
    customer_country: str = Field("", max_length=100)
    line_items: list[LineInput] = Field(min_length=1, max_length=100)


async def existing_customer(token: str, phone: str) -> dict | None:
    normalized = phone_key(phone)
    if not 6 <= len(normalized) <= 15:
        raise HTTPException(422, "Enter a valid customer phone number")
    search = quote(normalized[-6:], safe="")
    params = [("limit", "100")]
    page = await vendor_json("GET", "/customers", token, params=params, search=search)
    matches = [customer for customer in page.get("items", []) if phone_key(customer["phone"]) == normalized]
    if len(matches) > 1 or (page.get("has_more") and not matches):
        raise HTTPException(409, "Choose the customer from the directory")
    return matches[0] if matches else None


@router.post("/orders")
async def create_order(payload: WorkspaceOrder, token: SendoToken):
    customer_id = payload.customer_id
    if customer_id is None:
        customer = await existing_customer(token, payload.customer_phone)
        if customer is None:
            customer = await vendor_json("POST", "/customers", token, payload={
                "name": payload.customer_name, "phone": payload.customer_phone,
                "address": payload.customer_address1, "city": payload.customer_city,
            })
        customer_id = UUID(customer["id"])

    ids = [line.variant_id for line in payload.line_items]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "Add each product or variant once")
    # The legacy cart uses an even/odd variant key. Real variant IDs are
    # resolved from this vendor's catalog before the native order is written.
    variant_products = {}
    if any(line.variant_id % 2 == 0 and line.product_id is None for line in payload.line_items):
        for product in await vendor_rows(token, "products"):
            for variant in product.get("variants", []):
                variant_products[2 * variant["id"]] = product["id"]

    items = []
    for line in payload.line_items:
        key = line.variant_id
        product_id = (key - 1) // 2 if key % 2 else (line.product_id or variant_products.get(key))
        if key % 2 and line.product_id is not None and product_id != line.product_id:
            raise HTTPException(404, "Product or variant not available")
        if product_id is None:
            raise HTTPException(404, "Product or variant not available")
        items.append({"product_id": product_id, "variant_id": None if key % 2 else key // 2, "quantity": line.quantity})

    row = await vendor_json("POST", "/orders", token, payload={
        "request_id": str(payload.request_id), "customer_id": str(customer_id),
        "address": payload.customer_address1, "city": payload.customer_city, "items": items,
    })
    return {"data": order_view(row)}


class OrderStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_status: Literal["processing", "fulfilled", "new"]
    revision: int | None = Field(None, ge=1)


class OrderPayment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_status: Literal["unpaid", "partially_paid", "paid"]
    amount_paid: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    payment_note: str = Field("", max_length=2000)
    revision: int | None = Field(None, ge=1)


class OrderCancel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field("customer", max_length=200)
    revision: int | None = Field(None, ge=1)


@router.patch("/orders/{order_id}/status")
async def update_order_status(order_id: UUID, payload: OrderStatus, token: SendoToken):
    row = await vendor_json("PATCH", f"/orders/{order_id}/status", token, payload=payload.model_dump(exclude_none=True))
    return {"data": {**order_view(row), "updated_at": row.get("order_status_updated_at")}}


@router.patch("/orders/{order_id}/payment")
async def update_order_payment(order_id: UUID, payload: OrderPayment, token: SendoToken):
    row = await vendor_json("PATCH", f"/orders/{order_id}/payment", token, payload=payload.model_dump(mode="json", exclude_none=True))
    return {"data": order_view(row)}


@router.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: UUID, payload: OrderCancel, token: SendoToken):
    row = await vendor_json("POST", f"/orders/{order_id}/cancel", token, payload=payload.model_dump(exclude_none=True))
    return {"data": order_view(row)}
