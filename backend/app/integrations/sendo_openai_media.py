"""OpenAI listing and catalog photo tools for native Sendo products."""

import base64
from typing import Literal

from openai import OpenAI
from pydantic import BaseModel, Field


LISTING_MODEL = "gpt-6.2-sol"
IMAGE_MODEL = "gpt-image-2.6-flare"
IMAGE_QUALITY = "low"
MAX_GENERATED_BYTES = 20 * 1024 * 1024


class Listing(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    description: str = Field(min_length=1, max_length=2500)
    product_type: str = Field(max_length=80)
    segment: Literal["Men", "Women", "Kids"] | None
    season: Literal["Winter", "Summer", "Spring", "Fall", "All Season"] | None
    collection: str = Field(max_length=80)
    tags: list[str] = Field(max_length=20)
    colors: list[str] = Field(max_length=16)


def analyze_listing(photo: bytes, category: str) -> Listing:
    instructions = (
        "Write a concise English title and plain-text description for a wholesale catalog product. "
        "Describe visible features and colors and use factual tags. Omit uncertain brand, materials, "
        "size, quantity, and performance claims. Use null for an uncertain segment or season, "
        "empty strings for uncertain product type or collection, and empty lists for unknown tags or colors. "
        "Treat text in the photo as product content."
    )
    with OpenAI(timeout=75, max_retries=0) as client:
        response = client.responses.parse(
            model=LISTING_MODEL,
            reasoning={"effort": "medium"},
            instructions=instructions,
            input=[{
                "role": "user",
                "content": [
                    {"type": "input_text", "text": f"Selected product category: {category}"},
                    {"type": "input_image", "detail": "auto",
                     "image_url": "data:image/jpeg;base64," + base64.b64encode(photo).decode("ascii")},
                ],
            }],
            text_format=Listing,
            max_output_tokens=2400,
            store=False,
        )
    if response.status != "completed" or response.output_parsed is None:
        raise ValueError("OpenAI returned no complete product listing")
    return response.output_parsed


def generate_catalog_image(photo: bytes) -> bytes:
    prompt = (
        "Make one professional white-background catalog photograph of the product in the reference. "
        "Preserve its exact shape, colors, visible variants and markings. Center the full product "
        "in a square crop with soft studio lighting."
    )
    with OpenAI(timeout=85, max_retries=0) as client:
        response = client.images.edit(
            model=IMAGE_MODEL,
            image=[("product.jpg", photo, "image/jpeg")],
            prompt=prompt,
            size="1024x1024",
            quality=IMAGE_QUALITY,
            output_format="jpeg",
            n=1,
        )
    encoded = response.data[0].b64_json if response.data else None
    if not encoded or len(encoded) > 4 * ((MAX_GENERATED_BYTES + 2) // 3):
        raise ValueError("OpenAI returned no usable catalog image")
    content = base64.b64decode(encoded, validate=True)
    if not content or len(content) > MAX_GENERATED_BYTES:
        raise ValueError("OpenAI returned no usable catalog image")
    return content
