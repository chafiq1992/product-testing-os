"""Sendo's creative settings, using the shared social agent field names."""
from typing import Any

from app.social_agent.settings import IMAGE_MODELS, PIPELINE_DEFAULTS, TEXT_MODELS


STAGES = ("analyzer", "copy", "image_prompt")
DEFAULT_TEXT_MODEL = "gpt-6.2-sol"
_STAGE_PROMPTS = {
    "analyzer": "Turn the selected Sendo topic into a sharp brand brief for a Moroccan e-commerce merchant: the ambition or "
                "worry it speaks to, the brand message it proves, and the concrete proof points from the topic's fact.",
    "copy": "Write a confident, warm organic Instagram caption and a bold headline that make a Moroccan online merchant feel "
            "their brand and every parcel are in expert hands. Use accessible Modern Standard Arabic. Lead with the "
            "merchant's benefit, prove it with the topic's facts and end with one clear call to action.",
    "image_prompt": "Art-direct an original, premium editorial Instagram image that expresses care for the merchant's brand "
                    "and parcels. Use one focused subject, a specific composition and a visual idea tied to the topic's promise.",
}
BRAND_NOTES = (
    "Sendo (sendo.delivery) is the delivery partner for Moroccan e-commerce merchants: pickup and delivery, cash on delivery, "
    "free WhatsApp customer updates, live order tracking, a merchant dashboard and human support, from one connected team. "
    "What Sendo stands for: the merchant's brand comes first; every parcel matters; every order has a clear, complete history; "
    "every merchant gets close, dedicated support; drivers are trained to represent the merchant's brand at the door; rates "
    "are clear and competitive and get better as the merchant grows; and smart automated systems help merchants serve "
    "customers, collect their feedback and follow clear KPIs."
)
# Earlier built-in text. A saved copy that still matches it exactly was never
# edited by hand, so config loading replaces it with the current default.
LEGACY_DEFAULTS = {
    "brand_notes": ("Sendo is a parcel delivery and cash collection service for Moroccan e-commerce merchants.",),
    "analyzer_instructions": ("Turn the selected verified Sendo feature into a short, concrete brief for a Moroccan merchant. "
                              "Identify their question, the useful action, a truthful benefit and what the source cannot promise.",),
    "copy_instructions": ("Write a light, conversational organic Instagram caption and a brief headline for a Moroccan online "
                          "merchant. Use accessible Modern Standard Arabic. Base the post on one relevant merchant situation.",),
    "image_prompt_instructions": ("Art-direct an original, polished editorial Instagram image for the supplied merchant moment. "
                                  "Use one focused subject, a specific composition and a visual idea tied to the feature.",),
    "image_instructions": ("Use the official Sendo palette, clear hierarchy, tactile detail and generous safe margins. "
                           "Keep the focus on one Moroccan merchant moment. Integrate readable Arabic typography naturally.",),
}
DEFAULTS: dict[str, Any] = {
    "image_provider": "openai", "openai_image_model": PIPELINE_DEFAULTS["openai_image_model"],
    "gemini_image_model": "gemini-3.1-flash-image", "image_quality": PIPELINE_DEFAULTS["image_quality"],
    "image_size": PIPELINE_DEFAULTS["image_size"], "image_text_mode": "headline", "image_cta_ar": "",
    "caption_max_chars": PIPELINE_DEFAULTS["caption_max_chars"], "hashtags": [],
    "image_instructions": "Use the official Sendo palette, clear hierarchy, tactile detail and generous safe margins. "
                          "Keep the focus on one subject that shows care for a Moroccan merchant's brand and parcels. "
                          "Integrate readable Arabic typography naturally.",
    "cost_instructions": "Return concise structured results grounded in the supplied evidence.",
    "brand_notes": BRAND_NOTES,
}
for _stage in STAGES:
    DEFAULTS.update({
        f"{_stage}_model": DEFAULT_TEXT_MODEL, f"{_stage}_reasoning": "high",
        f"{_stage}_max_output_tokens": PIPELINE_DEFAULTS[f"{_stage}_max_output_tokens"],
        f"{_stage}_instructions": _STAGE_PROMPTS[_stage],
    })


def upgrade_saved(saved: dict[str, Any]) -> dict[str, Any]:
    """Swap untouched copies of earlier built-in text for the current defaults; keep anything edited by hand."""
    return {key: DEFAULTS[key] if value in LEGACY_DEFAULTS.get(key, ()) else value for key, value in saved.items()}


def validate_settings(config: dict[str, Any] | None) -> dict[str, Any]:
    """Extract and normalize creative fields from a complete or partial schedule configuration."""
    supplied = config or {}
    result = {key: supplied.get(key, default) for key, default in DEFAULTS.items()}
    choices = {
        "image_provider": ("openai", "gemini"), "openai_image_model": IMAGE_MODELS,
        "image_quality": ("low", "medium", "high"), "image_size": ("1024x1024", "1024x1280", "1024x1536"),
        "gemini_image_model": ("gemini-3.1-flash-image", "gemini-3.1-flash-lite-image", "gemini-3-pro-image"),
        "image_text_mode": ("none", "headline", "headline_benefit"),
    }
    bounds = {"caption_max_chars": (200, 1800)}
    for stage in STAGES:
        choices[f"{stage}_model"] = (DEFAULT_TEXT_MODEL, *TEXT_MODELS)
        choices[f"{stage}_reasoning"] = ("low", "medium", "high")
        bounds[f"{stage}_max_output_tokens"] = (1500, 12000)
    for key, options in choices.items():
        if result[key] not in options:
            raise ValueError(f"{key}: choose one of {', '.join(options)}")
    for key, (minimum, maximum) in bounds.items():
        if type(result[key]) is not int or not minimum <= result[key] <= maximum:
            raise ValueError(f"{key}: enter a whole number between {minimum} and {maximum}")
    for key in DEFAULTS:
        if key.endswith("_instructions"):
            value = result[key]
            if not isinstance(value, str) or not value.strip() or len(value) > 8000:
                raise ValueError(f"{key}: instructions must contain 1–8000 characters")
    for key, limit in (("brand_notes", 2000), ("image_cta_ar", 24)):
        if not isinstance(result[key], str) or len(result[key]) > limit:
            raise ValueError(f"{key}: enter up to {limit} characters")
    tags = result["hashtags"]
    if not isinstance(tags, list) or len(tags) > 8 or any(not isinstance(tag, str) or len(tag) > 80 for tag in tags):
        raise ValueError("hashtags: enter up to 8 tags, each no longer than 80 characters")
    result["hashtags"] = [tag.strip() for tag in tags if tag.strip()]
    return result
