"""Product photos and listing assistance for Sendo's native wholesale catalog."""

import hashlib
import io
import logging
import os
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.config import BASE_URL, UPLOADS_DIR
from app.sendo_wholesale import read_vendor_session, vendor_json
from app.sendo_wholesale_workspace import SendoToken, catalog_product


router = APIRouter(prefix="/api/wholesale/sendo/workspace", tags=["sendo-wholesale"])
log = logging.getLogger(__name__)
IMAGE_LIMIT = 5 * 1024 * 1024
CENT = Decimal("0.01")


def media_origin() -> str:
    return (os.getenv("SENDO_WHOLESALE_PUBLIC_ORIGIN") or BASE_URL or "https://pt.chattbase.site").rstrip("/")


def media_prefix(identity: dict) -> str:
    return f'sendo-wholesale-{identity["merchant_id"]}-{identity["vendor_id"]}-'


def owned_photo(identity: dict, image_url: str) -> Path:
    if not isinstance(image_url, str) or len(image_url) > 500:
        raise HTTPException(422, "Upload a product photo from this vendor workspace")
    try:
        parsed, origin = urlsplit(image_url), urlsplit(media_origin())
    except ValueError as error:
        raise HTTPException(422, "Upload a product photo from this vendor workspace") from error
    match = re.fullmatch(r"/uploads/(" + re.escape(media_prefix(identity)) + r"[a-f0-9]{32}\.jpg)", parsed.path)
    if (parsed.scheme, parsed.netloc) != (origin.scheme, origin.netloc) or not match or parsed.query or parsed.fragment:
        raise HTTPException(422, "Upload a product photo from this vendor workspace")
    path = Path(UPLOADS_DIR) / match[1]
    if not path.is_file():
        raise HTTPException(404, "Product photo not found. Upload it again.")
    return path


def normalize_photo(content: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(content), formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 24_000_000:
                raise ValueError("Image dimensions are too large")
            image = ImageOps.exif_transpose(image)
            image.thumbnail((2048, 2048))
            rgb = Image.new("RGB", image.size, "white")
            if "A" in image.getbands() or "transparency" in image.info:
                alpha = image.convert("RGBA")
                rgb.paste(alpha, mask=alpha.getchannel("A"))
            else:
                rgb.paste(image.convert("RGB"))
            converted = io.BytesIO()
            rgb.save(converted, format="JPEG", quality=90)
            return converted.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, ValueError, OSError) as error:
        raise HTTPException(422, "Choose a JPEG, PNG, or WebP product image") from error


def store_photo(identity: dict, content: bytes, key: str) -> str:
    name = f"{media_prefix(identity)}{key}.jpg"
    destination = Path(UPLOADS_DIR) / name
    if not destination.exists():
        temporary = destination.with_name(f".{name}.{uuid4().hex}.tmp")
        try:
            temporary.write_bytes(content)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    return f"{media_origin()}/uploads/{name}"


@router.post("/upload-image")
async def upload_photo(token: SendoToken, image: UploadFile = File(...), upload_id: UUID | None = Form(None)):
    identity, _ = await read_vendor_session(token)
    try:
        content = await image.read(IMAGE_LIMIT + 1)
    finally:
        await image.close()
    if len(content) > IMAGE_LIMIT:
        raise HTTPException(413, "Choose a product photo up to 5 MB")
    converted = await run_in_threadpool(normalize_photo, content)
    key = hashlib.sha256((str(upload_id or "") + ":").encode() + converted).hexdigest()[:32]
    url = await run_in_threadpool(store_photo, identity, converted, key)
    return {"data": {"url": url}}


class PhotoRequest(BaseModel):
    image_url: str = Field(max_length=500)
    target_category: str = Field("general", max_length=25)


async def analyze_photo(identity: dict, image: str, category: str, shared: dict | None = None):
    from app import main

    owned_photo(identity, image)
    if category not in main.WHOLESALE_STORE_TYPES:
        raise HTTPException(422, "Choose a product type")
    result = await main.api_wholesale_analyze_image(main.WholesaleAnalyzeImageRequest(
        image_url=image, target_category=category,
    ))
    ai = result.get("data")
    if not isinstance(ai, dict) or not ai.get("title"):
        raise HTTPException(502, "Could not analyze the product photo. Try again.")
    ai = dict(ai)
    details = shared or {}
    context = main._wholesale_product_ai_payload(
        vendor_name=identity["vendor_name"], store_type=category, title=ai.get("title"),
        description=". ".join(ai.get("benefits") or []), colors=ai.get("colors"),
        size_groups=details.get("size_groups"), explicit_variants=None, sale_price=details.get("sale_price"),
        compare_at_price=details.get("compare_at_price"), segment=ai.get("segment"), season=ai.get("season"),
        ai_data=ai,
    )
    title_prompt = main._wholesale_title_description_prompt_for(category)
    title_prompt = title_prompt.replace("EasyGros", "the vendor's store").replace("Shopify", "the catalog")
    try:
        copy = await run_in_threadpool(
            main.gen_title_and_description, context,
            {"name": f"{category} wholesale listing", "goal": "Write the catalog title and description for wholesale buyers."},
            prompt_override=title_prompt, image_urls=[image],
        ) or {}
        if copy.get("title"):
            ai["title"] = str(copy["title"])
        if copy.get("description"):
            ai["description"] = str(copy["description"])
    except Exception:
        log.warning("Wholesale listing copy unavailable, using the image analysis.")
    return ai


@router.post("/analyze-image")
async def analyze_image(payload: PhotoRequest, token: SendoToken):
    identity, _ = await read_vendor_session(token)
    return {"data": await analyze_photo(identity, payload.image_url, payload.target_category)}


async def generate_photo(identity: dict, source: str):
    from app import main

    path = owned_photo(identity, source)
    key = hashlib.sha256(("sendo-wholesale-photo-v1:" + path.name).encode()).hexdigest()[:32]
    output_name = f"{media_prefix(identity)}{key}.jpg"
    if (Path(UPLOADS_DIR) / output_name).is_file():
        return f"{media_origin()}/uploads/{output_name}"
    try:
        output = await run_in_threadpool(main.gen_clean_wholesale_product_image_openai, source, brand_easygros=False)
        decoded = main._wholesale_decode_data_url_image(output or "", "generated")
        if not decoded or len(decoded[1]) > 20 * 1024 * 1024:
            raise ValueError("No usable generated image")
        return await run_in_threadpool(store_photo, identity, normalize_photo(decoded[1]), key)
    except Exception as error:
        log.warning("Sendo wholesale image generation failed (%s).", type(error).__name__)
        raise HTTPException(502, "Could not generate a catalog image. Try again.") from error


@router.post("/generate-image")
async def generate_image(payload: PhotoRequest, token: SendoToken):
    identity, _ = await read_vendor_session(token)
    return {"data": {"url": await generate_photo(identity, payload.image_url)}}


def money(value, *, optional: bool = False):
    if value is None and optional:
        return None
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or result > Decimal("99999999.99"):
            raise ValueError("Amount out of range")
        return result.quantize(CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as error:
        raise HTTPException(422, "Check the product prices and costs") from error


def whole_number(value, upper: int) -> int:
    try:
        number = Decimal(str(value))
        if not number.is_finite() or not 1 <= number <= upper or number != number.to_integral_value():
            raise ValueError("Quantity out of range")
        return int(number)
    except (InvalidOperation, ValueError) as error:
        raise HTTPException(422, "Enter a whole number for packs and pieces per pack") from error


def native_draft(details: dict, request_id: str, images: list[str]) -> dict:
    from app import main

    category = details.get("store_type") or "general"
    groups = details.get("size_groups")
    if category not in main.WHOLESALE_STORE_TYPES or not isinstance(groups, list) or not 1 <= len(groups) <= 100:
        raise HTTPException(422, "Choose a product type and add a stock variant")
    try:
        draft = main.WholesaleProductCreate.model_validate(details)
        org = main._wholesale_build_product_organization(draft, store_type=category)
    except (ValueError, TypeError) as error:
        raise HTTPException(422, "Check the product title, description, and stock variants") from error
    base_sku = "WS-" + request_id.upper()
    title = str(draft.title or "").strip()[:255]
    if not title:
        raise HTTPException(422, "Enter a product title or generate it from the photo")
    combined_color = "/".join(str(color).strip() for color in (draft.colors or []) if str(color).strip())[:100]
    option_name = "Version" if category == "electronics" else "Size"
    variants = []
    size_labels = set()
    for index, group in enumerate(groups, start=1):
        if not isinstance(group, dict):
            raise HTTPException(422, "Check the product variants")
        pack = whole_number(group.get("pcs_per_crate"), 1_000_000)
        quantity = whole_number(group.get("crate_quantity"), 1_000_000_000)
        sale = money(group.get("sale_price", details.get("sale_price")))
        if not sale:
            raise HTTPException(422, "Enter a sale price greater than zero")
        compare_at = money(group.get("compare_at_price", details.get("compare_at_price")), optional=True)
        cost = money(group.get("cog_price", details.get("cog_price")), optional=True)
        if compare_at and compare_at <= sale:
            raise HTTPException(422, "Compare-at price must be above the sale price")
        label = str(group.get("label") or main._wholesale_variant_title(group.get("from"), group.get("to"), pack)).strip()[:85]
        if not label:
            raise HTTPException(422, "Enter a size or version")
        if label.casefold() in size_labels:
            label = f"{label} ({index})"
        size_labels.add(label.casefold())
        variant = {
            "title": label, "sku": (str(group.get("sku") or "").strip() or f"{base_sku}-{index}")[:100],
            "price": str(money(sale * pack)), "inventory": quantity, "units_per_pack": pack,
            "cost_per_unit": str(cost) if cost is not None else None,
            "compare_at_price": str(money(compare_at * pack)) if compare_at else None,
            "option_values": {option_name: label, **({"Color": combined_color} if combined_color else {})},
        }
        variants.append(variant)

    source_tags = [*(org.get("tags") or []), *(f"{key}:{org[key]}" for key in ("segment", "season", "collection") if org.get(key))]
    tags = [
        tag[:100] for tag in main._wholesale_unique_labels(source_tags)
        if not tag.lower().startswith(("vendor:", "vendor_id:", "merchant_account:", "ma:"))
    ]
    return {
        "title": title, "description": (draft.description or "")[:50000], "status": "active",
        "sku": base_sku, "price": str(min(Decimal(variant["price"]) for variant in variants)), "inventory": 0,
        "cost_per_unit": str(money(draft.cog_price)) if draft.cog_price is not None else None,
        "options": [
            {"name": option_name, "values": [variant["title"] for variant in variants]},
            *([{"name": "Color", "values": [combined_color]}] if combined_color else []),
        ],
        "variants": variants, "tags": main._wholesale_unique_labels(tags)[:50],
        "images": [{"url": image, "alt": title} for image in dict.fromkeys(images)],
        "collection_name": org.get("collection"),
    }


@router.post("/products")
async def create_product(details: dict, token: SendoToken):
    identity, _ = await read_vendor_session(token)
    try:
        request_id = UUID(details.get("request_id", "")).hex
    except (ValueError, AttributeError, TypeError) as error:
        raise HTTPException(422, "A product request ID is required") from error
    source = details.get("image_url")
    catalog = details.get("catalog_image_url")
    owned_photo(identity, source)
    if catalog:
        owned_photo(identity, catalog)
    draft = native_draft(details, request_id, [catalog or source])
    if not catalog:
        try:
            generated = await generate_photo(identity, source)
            draft["images"] = [{"url": generated, "alt": draft["title"]}]
        except HTTPException as error:
            if error.status_code != 502:
                raise
    product = await vendor_json("POST", "/products/catalog", token, payload=draft)
    return {"data": {"product": catalog_product(product)}}
