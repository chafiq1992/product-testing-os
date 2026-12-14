"""Post subjects for product posts, and the operator-approved Instagram DM offer.

Every post still features one real catalog product. The subject decides what the
post is about around that product: a parenting tip, a service promise, a light
moment, or an Instagram-only extra discount. Service promises come only from the
store's approved wording; offer numbers come only from catalog prices.

A subject is offered, never forced: the rotation proposes the least recently used
subjects and the copywriter keeps the first one that genuinely fits the product,
falling back to a product spotlight.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

DM_OFFER = "dm_offer"
DM_OFFER_CTA_AR = "أرسل لنا هذه الصورة"
DM_OFFER_CTA_DARIJA = "صيفطو لينا هاد التصويرة"
FALLBACK = "product_spotlight"
OPTION_COUNT = 3

# Order is the first-pass order for a fresh store. Each later post takes the
# least recently used subject whose requirements are met.
# "fit" says when the subject is a natural match for a product; "ask" is the kind
# of genuine comment question that suits it (never bait for likes, tags or keywords).
THEMES: list[dict[str, Any]] = [
    {"key": DM_OFFER, "title": "Instagram-only extra discount",
     "direction": "The extra Instagram discount on this exact product is the news. The poster's badge already shows the "
                  "percentage and its price line shows the prices, so the headline names the product or the follower "
                  "deal without repeating the percentage. Caption: what the product is in one line, then the computed "
                  "offer text, which already tells the whole price story (original price, current sale price, the "
                  "extra follower discount and the final price) and ends with the DM step; write no other price, "
                  "percentage or DM line. Generous and clear, never pushy or fake-urgent.",
     "fit": "Any product the code assigned an offer to.",
     "ask": "Which colour or size they would pick, so the DM can follow.",
     "visual": "Bold promotional energy: the product as hero with a large, clean discount sticker composition and "
               "confident sale typography. No fake countdowns, no extra price numbers beyond the supplied copy."},
    {"key": "parent_tip", "title": "Helpful tip for parents",
     "direction": "Open with one practical, specific tip a parent can use today that is about THIS product type and "
                  "one of its real features (sizing shoes with room at the toe, choosing a jacket size that fits over "
                  "a sweater, using an adjustable strap as the foot grows). The tip must be true for this product and "
                  "this season, then show how this exact piece makes the tip easy. 'Prepare it the night before' is "
                  "not a tip. Common sense only: no medical, safety or developmental claims.",
     "fit": "Clothing, shoes or sets where a real sizing, dressing, layering or care tip applies to this exact item "
            "in the current season. Not when the only possible tip is generic or belongs to another season.",
     "ask": "How they handle the same moment, or which size/age they usually buy.",
     "visual": "A calm, practical home moment that illustrates the tip, with the product as the clear hero."},
    {"key": "try_before_pay", "title": "Check and try before you pay", "requires": ["try_before_pay"],
     "direction": "Answer the worry of ordering children's items online: the parent checks and tries the items at "
                  "delivery before paying. Tie it to this product's size or colour. The headline may carry the promise; "
                  "the benefit line then gives a product fact, not the promise again. Keep the approved promise's "
                  "meaning; never extend it.",
     "fit": "Sized items (shoes, sets, outfits) or anything whose colour or size a parent wants to see first.",
     "ask": "Whether they prefer to see and try before paying, or which size they would order.",
     "visual": "The product laid neatly on top of an opened delivery parcel at a home doorstep, ready to be checked. "
               "No people, hands or vehicles."},
    {"key": "kids_closet", "title": "Irrakids, the closet in your kid's bedroom",
     "direction": "Present the store as an extra wardrobe for the child: the right outfit for any day is one tap away, "
                  "and today's pick is this garment. Say it in plain words, never as a literal image of the shop "
                  "inside the bedroom. Warm and playful, with the product named clearly.",
     "fit": "Everyday clothing (outfits, sets, jackets, dresses) that hangs in a wardrobe. Not shoes, slippers or bags.",
     "excludes": ["footwear", "bag"],
     "ask": "Which piece is missing from their child's wardrobe this season.",
     "visual": "A cheerful, tidy child's bedroom with an open wardrobe or closet suggesting a wide selection. Other "
               "garments appear only as soft, out-of-focus, generic shapes on hangers, clearly separate from the product, "
               "which is the large sharp hero in front."},
    {"key": "mom_moment", "title": "We understand moms",
     "direction": "Name one real moment in a mother's day that a visible feature of this exact product makes easier or "
                  "sweeter (a child who wants to dress alone, a cold walk to school, a photo-ready family day), with "
                  "warmth and empathy, speaking to the mother in the plural voice of the store. Never speak in the "
                  "child's voice, never default to 'a busy morning', never preachy or guilt-inducing.",
     "fit": "Products with a visible feature that helps in a daily moment (easy closures, a complete set, an outfit "
            "ready to wear).",
     "ask": "Their own version of that moment, answered in a few words.",
     "visual": "Soft, warm morning light at home; the product ready and inviting on a small chair or bed, a gentle "
               "family-home atmosphere without adding people."},
    {"key": "fast_delivery", "title": "Fast delivery to every city", "requires": ["fast_delivery"],
     "direction": "Lead with the approved delivery promise, tied to a real reason to want this exact product soon (an "
                  "outing this weekend, the cold arriving, a celebration). Do not reuse the 'it got too small? fast "
                  "delivery' opener. The benefit line gives a product fact; the promise is already in the headline "
                  "or caption.",
     "fit": "Any product, strongest for seasonal or occasion items.",
     "ask": "Which city they order from, or when they need it.",
     "visual": "A delivery parcel arriving at a home door with the product emerging from it, a sense of speed in the "
               "graphic design (motion lines, a clean arrow). No vehicles or people."},
    {"key": "light_humor", "title": "A light, funny moment",
     "direction": "Make parents smile with one affectionate, instantly understood joke that comes from a real, visible "
                  "feature of this product or a familiar kids-and-clothes moment it solves, then land on the product. "
                  "The joke must make sense without explanation. Never mock a child or a parent.",
     "fit": "Only when a visible feature or familiar moment of this product gives an obvious joke.",
     "ask": "Whether their child does the same thing.",
     "visual": "One witty, relevant visual joke in the scene, clearly separate from the product."},
    {"key": "easy_exchange", "title": "Easy exchange, even after delivery", "requires": ["easy_exchange"],
     "direction": "Remove the size and fit worry for this exact item: customers can still exchange it after receiving "
                  "the order. The benefit line gives a product fact, not the promise again. Keep the approved "
                  "promise's meaning; never extend it.",
     "fit": "Sized items: shoes, clothing and sets. Not bags or other items without a size.",
     "excludes": ["bag"],
     "ask": "Which size they would choose for their child's age.",
     "visual": "The product with a friendly, clean exchange graphic (two gentle circular arrows) placed apart from it."},
    {"key": FALLBACK, "title": "Why parents love this piece",
     "direction": "Spotlight the product's most convincing real, visible detail and the moment a parent would want it. "
                  "If the catalog shows a real markdown, make the saving clear.",
     "fit": "Every product. Use it whenever the other offered subjects would need a stretch.",
     "ask": "Which colour or detail they like most, or which occasion they would choose it for.",
     "visual": "A premium, product-first hero composition with one relevant visual surprise."},
    {"key": "quality_first", "title": "Quality we would accept for our own kids", "requires": ["quality_first"],
     "direction": "Let the headline point to a visible detail of this product that shows care (finishing, a closure, a "
                  "complete set, a clean print), stated with confidence, never as a question. The caption then says "
                  "the store chooses quality first and puts itself in the parents' place. Do not reuse the 'we choose "
                  "it as for our own children' headline. Speak about the store's standard; never invent fabric or "
                  "durability facts.",
     "fit": "Any product with a clearly visible, well-made detail.",
     "ask": "What they check first when they buy clothes for their child.",
     "visual": "The product presented like a premium boutique piece under clean light, with a separate magnifying-glass "
               "prop suggesting careful selection."},
    {"key": "shop_from_home", "title": "Shop from your couch", "requires": ["home_delivery"],
     "direction": "Celebrate shopping for this product from home: no going from shop to shop with the children, the "
                  "order comes to the door. The headline names the product and its best detail; do not build it "
                  "on the couch ('الأريكة') again.",
     "fit": "Any product.",
     "ask": "Whether they prefer shopping from home or in stores with the children.",
     "visual": "A cozy, sunlit home corner (a rug, a window seat or a low table) with the product displayed in it and "
               "a smartphone cue with no readable screen."},
    {"key": "occasion", "title": "Ready for the moment",
     "direction": "Connect the product to one specific moment it clearly suits (a party dress for a celebration, "
                  "sports sandals for a park outing, pyjamas for bedtime, a warm set for a cold school morning). Never "
                  "pair it with a moment it does not suit or a season it does not belong to.",
     "fit": "Products with an obvious use: party, outing, school, sleep, sport or a clear season.",
     "ask": "Which occasion they would choose it for.",
     "visual": "A scene that evokes the chosen moment, with the product as the large hero."},
]
THEME_KEYS = tuple(theme["key"] for theme in THEMES)
_BY_KEY = {theme["key"]: theme for theme in THEMES}

CONTENT_DEFAULTS: dict[str, Any] = {
    "content_themes_enabled": True,
    # Promise key -> approved customer-facing Arabic wording. Empty keeps those subjects off.
    "brand_promises": {},
    "dm_offer_enabled": False,
    "dm_offer_extra_percent": 25,
    "dm_offer_max_total_percent": 70,
    "dm_offer_min_extra_percent": 10,
    "dm_offer_every": 4,
    "dm_offer_valid_days": 7,
}

_MONTHS_AR = ("يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر")
# Month names as written in Morocco.
_MONTHS_DARIJA = ("يناير", "فبراير", "مارس", "أبريل", "ماي", "يونيو", "يوليوز", "غشت", "شتنبر", "أكتوبر", "نونبر", "دجنبر")


def is_darija(config: dict[str, Any]) -> bool:
    return str(config.get("copy_language") or "darija") != "fusha"


def discount_badge(percent: int, config: dict[str, Any]) -> str:
    return f"{'تخفيض' if is_darija(config) else 'خصم'} {percent}٪"
# Moroccan retail selling seasons: winter clothing sells from November to February.
# Product ranking (shopify.current_season) and post copy share this calendar.
_SEASONS = {11: "winter", 12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring",
            5: "summer", 6: "summer", 7: "summer", 8: "summer", 9: "autumn", 10: "autumn"}


def selling_season(when: datetime) -> str:
    return _SEASONS[when.month]
# Product kinds that some subjects never fit: a wardrobe post about slippers, or an
# exchange-the-size post about a backpack, both seen in live posts.
_KIND_PATTERNS = {
    "footwear": re.compile(r"\b(shoes?|sneakers?|sandals?|boots?|slippers?|clogs?|trainers?|loafers?|espadrilles?)\b"
                           r"|حذاء|أحذية|صندل|شبشب", re.IGNORECASE),
    "bag": re.compile(r"\b(backpacks?|bags?|handbags?|schoolbags?)\b|حقيبة", re.IGNORECASE),
}


def product_kinds(product: dict[str, Any]) -> set[str]:
    # Title and type only: catalog tags are noisy (a backpack is tagged "shoes").
    text = " ".join([str(product.get("title") or ""), str(product.get("product_type") or "")])
    return {kind for kind, pattern in _KIND_PATTERNS.items() if pattern.search(text)}


def validate(config: dict[str, Any]) -> None:
    """Reject invalid content settings before they are stored."""
    for key in ("content_themes_enabled", "dm_offer_enabled"):
        if not isinstance(config.get(key), bool):
            raise ValueError(f"{key}: choose true or false")
    bounds = {"dm_offer_extra_percent": (0, 25), "dm_offer_max_total_percent": (10, 90),
              "dm_offer_min_extra_percent": (1, 25), "dm_offer_every": (2, 10), "dm_offer_valid_days": (1, 30)}
    for key, (low, high) in bounds.items():
        value = config.get(key)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key}: enter a whole number between {low} and {high}")
    promises = config.get("brand_promises")
    if not isinstance(promises, dict) or len(promises) > 12 or any(
        not isinstance(k, str) or not isinstance(v, str) or len(k) > 40 or len(v) > 240 for k, v in promises.items()
    ):
        raise ValueError("brand_promises: up to 12 approved promises, each up to 240 characters")


def approved_promises(config: dict[str, Any]) -> dict[str, str]:
    return {k: v.strip() for k, v in (config.get("brand_promises") or {}).items() if isinstance(v, str) and v.strip()}


def posting_context(config: dict[str, Any], publish_at: datetime | None) -> dict[str, str]:
    """The local posting date and Moroccan season, so copy never pairs a product with the wrong weather."""
    start = publish_at or datetime.now(timezone.utc).replace(tzinfo=None)
    start = start.replace(tzinfo=timezone.utc) if start.tzinfo is None else start
    local = start.astimezone(ZoneInfo(str(config.get("timezone") or "Africa/Casablanca")))
    return {"local_date": local.date().isoformat(), "season": _SEASONS[local.month], "country": "Morocco"}


def _money(value: Decimal) -> str:
    value = value.quantize(Decimal("0.01"), ROUND_HALF_UP)
    return f"{value:f}".removesuffix(".00")


def dm_offer(product: dict[str, Any], config: dict[str, Any], publish_at: datetime | None) -> dict[str, Any] | None:
    """Compute the stacked Instagram offer from catalog prices, or None when it should not run."""
    if not config.get("dm_offer_enabled"):
        return None
    try:
        price = Decimal(str(product.get("price")))
        compare = Decimal(str(product.get("compare_at_price"))) if product.get("compare_at_price") is not None else price
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not (price.is_finite() and compare.is_finite()) or price <= 0:
        return None
    original = max(compare, price)
    # Same whole-percent rounding as the catalog discount badge.
    existing = int(((original - price) * 100 / original).to_integral_value(ROUND_DOWN))
    extra = min(int(config.get("dm_offer_extra_percent") or 0), int(config.get("dm_offer_max_total_percent") or 0) - existing)
    if extra < int(config.get("dm_offer_min_extra_percent") or 1):
        return None
    total = existing + extra
    final = (original * (100 - total) / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
    zone = ZoneInfo(str(config.get("timezone") or "Africa/Casablanca"))
    start = (publish_at or datetime.now(timezone.utc).replace(tzinfo=None))
    start = start.replace(tzinfo=timezone.utc) if start.tzinfo is None else start
    until = start.astimezone(zone).date() + timedelta(days=int(config.get("dm_offer_valid_days") or 7))
    darija = is_darija(config)
    until_ar = f"{until.day} {(_MONTHS_DARIJA if darija else _MONTHS_AR)[until.month - 1]}"
    original_ar, sale_ar, final_ar = _money(original), _money(price), _money(final)
    # The whole price story comes from code: compare-at is the original price, the
    # catalog price is the sale price, and the extra points are added to the existing
    # discount, both measured from the original price, never applied to the sale price.
    # The text ends with the only DM step of the post, so captions add no other one.
    if darija:
        if existing > 0:
            story = (f"الثمن الأصلي {original_ar} درهم، ودابا راه بـ{sale_ar} درهم بتخفيض {existing}٪. "
                     f"ولمتابعينا فإنستغرام زدنا عليه {extra}٪، يعني التخفيض كامل {total}٪ من الثمن الأصلي، "
                     f"والثمن كيولي {final_ar} درهم.")
        else:
            story = (f"عرض خاص لمتابعينا فإنستغرام: تخفيض {total}٪، والثمن كيولي {final_ar} درهم "
                     f"عوض {original_ar} درهم.")
        text = (f"{story} صيفطو لينا تصويرة ديال هاد البوست فالخاص باش تستافدو من العرض، "
                f"والعرض صالح حتى لآخر نهار {until_ar}.")
        price_line = f"{final_ar} درهم عوض {original_ar} درهم"
        cta = DM_OFFER_CTA_DARIJA
    elif existing > 0:
        story = (f"السعر الأصلي {original_ar} درهم، وسعره الحالي بعد التخفيض {sale_ar} درهم (خصم {existing}٪). "
                 f"ولمتابعينا على إنستغرام خصم إضافي {extra}٪، فيصبح الخصم الإجمالي {total}٪ من السعر الأصلي، "
                 f"ويصبح السعر {final_ar} درهم.")
    else:
        story = (f"عرض خاص بمتابعينا على إنستغرام: خصم {total}٪، فيصبح السعر {final_ar} درهم "
                 f"بدلاً من {original_ar} درهم.")
    if not darija:
        text = (f"{story} أرسلوا لنا صورة هذا المنشور في رسائل إنستغرام للاستفادة، "
                f"والعرض صالح حتى نهاية يوم {until_ar}.")
        price_line = f"{final_ar} درهم بدلاً من {original_ar} درهم"
        cta = DM_OFFER_CTA_AR
    return {
        "existing_percent": existing, "extra_percent": extra, "total_percent": total,
        "original_price_mad": original_ar, "sale_price_mad": sale_ar, "final_price_mad": final_ar,
        "valid_until": until.isoformat(),
        "offer_text_ar": text, "badge_ar": discount_badge(total, config),
        "price_line_ar": price_line, "cta_ar": cta,
    }


def choose(recent_themes: list[str | None], product: dict[str, Any], config: dict[str, Any],
           publish_at: datetime | None) -> dict[str, Any] | None:
    """Pick this post's subject. recent_themes lists earlier posts' subjects, most recent first.

    The returned subject is the rotation's first choice. Its "options" also list the
    next eligible subjects and the product spotlight, so the copywriter can keep the
    first one that genuinely fits the product instead of forcing it.
    """
    if not config.get("content_themes_enabled", True):
        return None
    promises = approved_promises(config)
    context = posting_context(config, publish_at)
    since_offer = next((i for i, key in enumerate(recent_themes) if key == DM_OFFER), len(recent_themes))
    if config.get("dm_offer_enabled") and since_offer >= int(config.get("dm_offer_every") or 4) - 1:
        offer = dm_offer(product, config, publish_at)
        if offer:
            return _subject(THEMES[0], promises, offer, [THEMES[0]], context)
    kinds = product_kinds(product)
    available = [t for t in THEMES[1:] if all(key in promises for key in t.get("requires", []))
                 and not kinds & set(t.get("excludes", []))]
    if not available:
        return None

    def last_used(theme: dict[str, Any]) -> int:
        return next((i for i, key in enumerate(recent_themes) if key == theme["key"]), len(recent_themes) + 1)

    choices = [t for t in available if not recent_themes or t["key"] != recent_themes[0]] or available
    # Least recently used first; list order breaks ties for subjects never used.
    ranked = sorted(choices, key=lambda t: (last_used(t), -THEMES.index(t)), reverse=True)
    options = ranked[:OPTION_COUNT - 1]
    fallback = _BY_KEY[FALLBACK]
    if fallback not in options and fallback in choices:
        options.append(fallback)
    else:
        options = ranked[:OPTION_COUNT]
    return _subject(ranked[0], promises, None, options, context)


def _option(theme: dict[str, Any], promises: dict[str, str]) -> dict[str, Any]:
    return {"key": theme["key"], "title": theme["title"], "direction": theme["direction"], "fit": theme["fit"],
            "comment_question_idea": theme["ask"], "visual_hint": theme["visual"],
            "promises": {k: promises[k] for k in theme.get("requires", [])}}


def _subject(theme: dict[str, Any], promises: dict[str, str], offer: dict[str, Any] | None,
             options: list[dict[str, Any]], context: dict[str, str]) -> dict[str, Any]:
    return {**_option(theme, promises), "dm_offer": offer, "posting_context": context,
            "options": [_option(item, promises) for item in options]}


def select_option(subject: dict[str, Any] | None, key: str | None) -> dict[str, Any] | None:
    """Return the subject the copywriter kept, limited to what the rotation offered."""
    if not subject:
        return None
    options = {item["key"]: item for item in subject.get("options") or [subject]}
    chosen = options.get(str(key or "")) or options.get(subject["key"]) or next(iter(options.values()))
    result = {**subject, **chosen}
    if chosen["key"] != DM_OFFER:
        result["dm_offer"] = None
    return result
