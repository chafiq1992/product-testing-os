import json
from datetime import datetime
from decimal import Decimal
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.social_agent import content_themes as themes
from app.social_agent import openai_agents as agents
from app.social_agent import repository as repo
from app.social_agent import service

URL = "https://irraki.com/products/item"
OFFER_ON = {**themes.CONTENT_DEFAULTS, "dm_offer_enabled": True, "timezone": "Africa/Casablanca"}
PROMISES = {
    "try_before_pay": "يمكنكم معاينة المنتجات وتجربتها عند الاستلام قبل الدفع.",
    "easy_exchange": "يمكنكم استبدال القطع حتى بعد استلام الطلب.",
    "fast_delivery": "توصيل إلى جميع المدن المغربية خلال 24 إلى 48 ساعة.",
    "quality_first": "نختار الجودة أولاً لأننا نضع أنفسنا مكان الأهل.",
    "home_delivery": "نوصل طلبكم إلى باب بيتكم.",
}
PUBLISH = datetime(2026, 11, 26, 20, 30)  # UTC; 21:30 in Casablanca
OFFER_FUSHA = {**OFFER_ON, "copy_language": "fusha"}


def test_darija_offer_tells_the_same_price_story_and_ends_with_the_only_dm_step():
    offer = themes.dm_offer({"price": 140, "compare_at_price": 200}, OFFER_ON, PUBLISH)
    assert (offer["existing_percent"], offer["extra_percent"], offer["total_percent"]) == (30, 25, 55)
    assert offer["badge_ar"] == "تخفيض 55٪" and offer["price_line_ar"] == "90 درهم عوض 200 درهم"
    assert offer["cta_ar"] == "صيفطو لينا هاد التصويرة"
    text = offer["offer_text_ar"]
    for part in ("الثمن الأصلي 200 درهم", "ودابا راه بـ140 درهم بتخفيض 30٪", "زدنا عليه 25٪",
                 "التخفيض كامل 55٪ من الثمن الأصلي", "والثمن كيولي 90 درهم", "فالخاص", "حتى لآخر نهار 3 دجنبر"):
        assert part in text
    assert text.index("200 درهم") < text.index("140 درهم") < text.index("90 درهم")
    assert text.rstrip(".").endswith("3 دجنبر") and text.count("صيفطو") == 1
    plain = themes.dm_offer({"price": 100}, OFFER_ON, PUBLISH)
    assert "75 درهم عوض 100 درهم" in plain["offer_text_ar"] and "بتخفيض" not in plain["offer_text_ar"]


def test_extra_discount_stacks_on_the_existing_discount_against_the_original_price():
    offer = themes.dm_offer({"price": 140, "compare_at_price": 200}, OFFER_FUSHA, PUBLISH)
    assert (offer["existing_percent"], offer["extra_percent"], offer["total_percent"]) == (30, 25, 55)
    assert offer["final_price_mad"] == "90" and offer["original_price_mad"] == "200"
    assert offer["badge_ar"] == "خصم 55٪" and offer["price_line_ar"] == "90 درهم بدلاً من 200 درهم"
    assert offer["valid_until"] == "2026-12-03"
    assert offer["sale_price_mad"] == "140"
    text = offer["offer_text_ar"]
    # Original (compare-at) -> current sale price -> follower price, all from code.
    for part in ("السعر الأصلي 200 درهم", "بعد التخفيض 140 درهم (خصم 30٪)", "خصم إضافي 25٪",
                 "فيصبح الخصم الإجمالي 55٪ من السعر الأصلي", "ويصبح السعر 90 درهم", "رسائل إنستغرام",
                 "حتى نهاية يوم 3 ديسمبر"):
        assert part in text
    assert text.index("200 درهم") < text.index("140 درهم") < text.index("90 درهم")


@pytest.mark.parametrize("price, compare, total, final", [
    (149.99, 249.99, 65, "87.50"),   # live post: 40% off + 25 = 65% of 249.99, not 65% of the 149.99 sale price
    (299.99, 379.99, 46, "205.19"),  # live post: 21% + 25
    (99.99, 228.99, 70, "68.70"),    # live post: 56% already, so only 14 extra points under the 70% cap
])
def test_extra_points_add_to_the_existing_discount_from_the_original_price(price, compare, total, final):
    offer = themes.dm_offer({"price": price, "compare_at_price": compare}, OFFER_ON, PUBLISH)
    assert (offer["total_percent"], offer["final_price_mad"]) == (total, final)
    assert offer["existing_percent"] + offer["extra_percent"] == total and offer["extra_percent"] <= 25
    applied_to_sale = Decimal(str(price)) * (100 - total) / 100
    assert Decimal(final) > applied_to_sale


def test_total_discount_is_capped_and_tiny_extras_are_skipped():
    # 67% off already: the cap leaves only 3 extra points, below the 10-point minimum.
    assert themes.dm_offer({"price": 39, "compare_at_price": 119.99}, OFFER_ON, PUBLISH) is None
    capped = themes.dm_offer({"price": 50, "compare_at_price": 100}, OFFER_ON, PUBLISH)
    assert (capped["extra_percent"], capped["total_percent"], capped["final_price_mad"]) == (20, 70, "30")
    cents = themes.dm_offer({"price": 249.99, "compare_at_price": 309.99}, OFFER_ON, PUBLISH)
    assert (cents["existing_percent"], cents["total_percent"], cents["final_price_mad"]) == (19, 44, "173.59")


def test_offer_without_a_catalog_markdown_and_invalid_inputs():
    plain = themes.dm_offer({"price": 100}, OFFER_FUSHA, PUBLISH)
    assert plain["total_percent"] == 25 and plain["final_price_mad"] == "75"
    assert "بعد التخفيض" not in plain["offer_text_ar"] and "75 درهم بدلاً من 100 درهم" in plain["offer_text_ar"]
    assert themes.dm_offer({"price": 100}, {**OFFER_ON, "dm_offer_enabled": False}, PUBLISH) is None
    assert themes.dm_offer({"price": "NaN"}, OFFER_ON, PUBLISH) is None
    assert themes.dm_offer({"price": 0}, OFFER_ON, PUBLISH) is None


def test_every_fourth_post_is_an_offer_when_the_product_qualifies():
    product = {"price": 140, "compare_at_price": 200}
    assert themes.choose([None, None, None], product, OFFER_ON, PUBLISH)["key"] == "dm_offer"
    assert themes.choose(["parent_tip", "dm_offer"], product, OFFER_ON, PUBLISH)["key"] != "dm_offer"
    # A product that cannot carry a meaningful extra gets another subject instead.
    deep = {"price": 39, "compare_at_price": 119.99}
    assert themes.choose([None, None, None], deep, OFFER_ON, PUBLISH)["key"] != "dm_offer"


def test_subjects_rotate_and_promise_subjects_need_approved_wording():
    product = {"price": 100}
    no_promises = {**themes.CONTENT_DEFAULTS}
    needs_promise = {t["key"] for t in themes.THEMES if t.get("requires")}
    eligible = [t["key"] for t in themes.THEMES[1:] if not t.get("requires")]
    seen, recent = [], []
    for _ in range(len(eligible) + 1):
        key = themes.choose(recent, product, no_promises, PUBLISH)["key"]
        seen.append(key)
        recent.insert(0, key)
    # Every eligible subject is used once before the cycle starts again with the oldest one.
    assert sorted(seen[:-1]) == sorted(eligible) and seen[-1] == seen[0]
    assert not needs_promise & set(seen)
    with_promises = {**themes.CONTENT_DEFAULTS, "brand_promises": PROMISES}
    picked = themes.choose([], product, with_promises, PUBLISH)
    assert picked["key"] == "parent_tip"
    trial = themes.choose(["parent_tip"], product, with_promises, PUBLISH)
    assert trial["key"] == "try_before_pay" and trial["promises"] == {"try_before_pay": PROMISES["try_before_pay"]}
    assert themes.choose(["kids_closet"], product, {**themes.CONTENT_DEFAULTS, "content_themes_enabled": False}, PUBLISH) is None


def test_offer_poster_text_is_exact_and_overrides_the_price_badge():
    offer = themes.dm_offer({"price": 140, "compare_at_price": 200}, OFFER_ON, PUBLISH)
    copy = agents._image_copy({"price": 140, "compare_at_price": 200},
                              {"image_headline_ar": "عرض لمتابعينا", "image_benefit_ar": "ignored", "dm_offer": offer}, {})
    assert copy == {"headline_ar": "عرض لمتابعينا", "benefit_ar": "90 درهم عوض 200 درهم",
                    "badge_ar": "تخفيض 55٪", "cta_ar": "صيفطو لينا هاد التصويرة", "follow_text": "تابعونا لأحسن العروض"}
    fusha = themes.dm_offer({"price": 140, "compare_at_price": 200}, OFFER_FUSHA, PUBLISH)
    copy = agents._image_copy({"price": 140}, {"image_headline_ar": "عرض", "dm_offer": fusha}, {"copy_language": "fusha"})
    assert (copy["benefit_ar"], copy["badge_ar"], copy["cta_ar"]) == ("90 درهم بدلا من 200 درهم", "خصم 55٪", "أرسل لنا هذه الصورة")


def test_review_requires_the_exact_assigned_offer_and_accepts_approved_promises():
    offer = themes.dm_offer({"price": 140, "compare_at_price": 200}, OFFER_ON, PUBLISH)
    good = {"caption_ar": f"عرض رائع.\n{offer['offer_text_ar']}\n{URL}", "offer_type": "dm_offer", "dm_offer": offer}
    assert agents.deterministic_review({"url": URL}, good, {}) == []
    altered = {**good, "caption_ar": f"عرض رائع بخصم 60٪.\n{URL}"}
    assert "Instagram offer text does not match the computed offer exactly" in agents.deterministic_review({"url": URL}, altered, {})
    invented = {"caption_ar": f"خصم إضافي!\n{URL}", "offer_type": "dm_offer"}
    assert "Instagram offer was not assigned by the offer rotation" in agents.deterministic_review({"url": URL}, invented, {})
    promise = {"caption_ar": f"رضاكم مضمون 100% معنا.\n{URL}", "offer_type": "none"}
    assert agents.deterministic_review({"url": URL}, promise, {})  # unapproved: still blocked
    approved = {"brand_promises": {"satisfaction": "رضاكم مضمون 100% أو نستبدل القطعة."}}
    assert agents.deterministic_review({"url": URL}, promise, approved) == []


def test_strategy_carries_the_subject_and_inserts_the_offer_before_the_url(monkeypatch):
    calls = []

    def response(**kwargs):
        calls.append(kwargs)
        return {
            "analyzer": {"verified_facts": "Blue hat"},
            "copy": {"caption_ar": f"قبعة لصغيركم.\n{URL}", "angle": "Offer", "offer_type": "value",
                     "image_headline_ar": "عرض لمتابعينا", "image_benefit_ar": "x", "visual_directions": []},
            "image_prompt": {"visual_directions": ["Sticker sale scene"], "rationale_en": "Offer energy"},
        }[kwargs["stage"]]

    monkeypatch.setattr(agents, "_response_json", response)
    product = {"title": "Hat", "url": URL, "price": 140, "compare_at_price": 200, "images": [{"url": "https://s/h.png"}]}
    config = {**repo.DEFAULT_CONFIG, "dm_offer_enabled": True, "brand_promises": PROMISES}
    subject = themes.choose([None, None, None], product, config, PUBLISH)
    strategy = agents.create_strategy(product, config, {}, slot="rolling", position=0, subject=subject)
    copy_context = json.loads(calls[1]["user"])
    assert [option["key"] for option in copy_context["post_subject_options"]] == ["dm_offer"]
    assert calls[1]["schema"]["properties"]["subject_key"]["enum"] == ["dm_offer"]
    assert copy_context["approved_dm_offer"]["total_percent"] == 55
    assert "post_subject_visual_hint" in json.loads(calls[2]["user"])
    offer_text = subject["dm_offer"]["offer_text_ar"]
    assert strategy["offer_type"] == "dm_offer" and strategy["theme"] == "dm_offer"
    assert strategy["caption_ar"].index(offer_text) < strategy["caption_ar"].index(URL)
    assert strategy["image_copy"]["badge_ar"] == "تخفيض 55٪"
    assert agents.deterministic_review(product, strategy, config) == []


def test_model_cannot_self_assign_an_offer(monkeypatch):
    monkeypatch.setattr(agents, "_response_json", lambda **kw: {
        "analyzer": {}, "copy": {"caption_ar": URL, "offer_type": "dm_offer", "visual_directions": []},
        "image_prompt": {"visual_directions": ["x"], "rationale_en": "y"}}[kw["stage"]])
    product = {"url": URL, "price": 100, "images": []}
    subject = themes.choose(["dm_offer"], product, {**repo.DEFAULT_CONFIG}, PUBLISH)
    strategy = agents.create_strategy(product, repo.DEFAULT_CONFIG, {}, slot="rolling", position=0, subject=subject)
    assert strategy["offer_type"] == "none" and "dm_offer" not in strategy


@pytest.mark.parametrize("patch", [{"dm_offer_extra_percent": 30}, {"dm_offer_enabled": "yes"},
                                   {"brand_promises": {"x": "y" * 241}}, {"dm_offer_every": 1}])
def test_invalid_content_settings_are_rejected(patch):
    with pytest.raises(ValueError):
        repo.save_config("themes_" + uuid4().hex, patch)


def test_prepare_one_rotates_subjects_from_recent_posts(monkeypatch):
    store = "themes_" + uuid4().hex
    repo.save_config(store, {"enabled": True, "live_publish": False, "dm_offer_enabled": True,
                             "brand_promises": PROMISES})
    product = {"id": "p1", "title": "Set", "url": URL, "price": 140, "compare_at_price": 200,
               "images": [{"url": "https://s/p.png"}]}
    run = repo.create_run(store, store + ":t", "rolling", 2, {
        "local_date": "2026-11-26", "products": [product, {**product, "id": "p2"}],
        "scheduled_for": ["2026-11-26T12:00:00Z", "2026-11-26T12:30:00Z"],
    })
    seen = []

    def fake_strategy(product, config, learning, *, slot, position, subject=None, recent_copy=None):
        seen.append(subject["key"])
        return {"theme": subject["key"], "visual_directions": ["d"], "image_copy": {"headline_ar": "h"}}

    monkeypatch.setattr(service, "create_strategy", fake_strategy)
    monkeypatch.setattr(service, "generate_candidate", Mock(return_value="draft"))
    monkeypatch.setattr(service, "review_candidate", Mock(return_value={"decision": "approve", "score": 95}))
    monkeypatch.setattr(service, "data_url_bytes", Mock(return_value=(b"x", "image/png")))
    monkeypatch.setattr(service.shopify, "upload_file_bytes", Mock(return_value={"url": "https://s/u.png"}))
    service.prepare_one(run["id"])
    service.prepare_one(run["id"])
    # First post of a new store has no history, so it is not an offer; the next subject differs.
    assert seen[0] == "parent_tip" and seen[1] != seen[0]


def test_rotation_offers_alternatives_and_a_spotlight_fallback_instead_of_forcing_a_subject():
    product = {"price": 100}
    subject = themes.choose([], product, {**themes.CONTENT_DEFAULTS}, PUBLISH)
    assert subject["key"] == "parent_tip"
    assert [o["key"] for o in subject["options"]] == ["parent_tip", "kids_closet", "product_spotlight"]
    assert all(o["fit"] and o["comment_question_idea"] for o in subject["options"])
    assert subject["posting_context"] == {"local_date": "2026-11-26", "season": "winter", "country": "Morocco"}
    # The spotlight was just used, so it is not offered again; the next eligible subjects are.
    recent = themes.choose(["product_spotlight"], product, {**themes.CONTENT_DEFAULTS}, PUBLISH)
    assert "product_spotlight" not in [o["key"] for o in recent["options"]] and len(recent["options"]) == 3
    # An offer post has exactly one option: the offer.
    offer = themes.choose([None, None, None], {"price": 140, "compare_at_price": 200}, OFFER_ON, PUBLISH)
    assert [o["key"] for o in offer["options"]] == ["dm_offer"]


def test_select_option_never_leaves_the_offered_subjects_or_keeps_an_unchosen_offer():
    subject = themes.choose([], {"price": 100}, {**themes.CONTENT_DEFAULTS}, PUBLISH)
    assert themes.select_option(subject, "kids_closet")["key"] == "kids_closet"
    assert themes.select_option(subject, "fast_delivery")["key"] == "parent_tip"  # not offered
    assert themes.select_option(None, "kids_closet") is None
    offer = themes.choose([None, None, None], {"price": 140, "compare_at_price": 200}, OFFER_ON, PUBLISH)
    assert themes.select_option(offer, "dm_offer")["dm_offer"]["total_percent"] == 55


def _copy_reply(**overrides):
    reply = {"angle": "Moment", "subject_key": "kids_closet", "subject_fit_en": "Everyday set for the wardrobe",
             "product_truth_en": "Two-piece blue set", "scene_en": "Set hanging at the front of an open wardrobe",
             "headline_logic_en": "The headline names the set the image shows",
             "image_headline_ar": "طقم أزرق لكل يوم", "image_benefit_ar": "قطعتان متناسقتان",
             "hook_ar": "خزانة الصغير تكتمل بقطعة واحدة.", "body_ar": "طقم من قطعتين.",
             "engagement_question_ar": "أي لون تفضلون لطفلكم", "cta_ar": "اطلبوه من الرابط.",
             "caption_ar": f"خزانة الصغير تكتمل بقطعة واحدة.\nطقم من قطعتين.\nاطلبوه من الرابط.\n{URL}",
             "offer_type": "value", "visual_directions": []}
    reply.update(overrides)
    return reply


def test_copywriter_keeps_the_fitting_subject_and_the_art_director_stages_its_scene(monkeypatch):
    calls = []

    def response(**kwargs):
        calls.append(kwargs)
        return {"analyzer": {"verified_facts": "Blue set", "subject_fit": "parent_tip: weak"},
                "copy": _copy_reply(),
                "image_prompt": {"visual_directions": ["Wardrobe"], "rationale_en": "Scene"}}[kwargs["stage"]]

    monkeypatch.setattr(agents, "_response_json", response)
    product = {"title": "Set", "url": URL, "price": 100, "images": [{"url": "https://s/p.png"}]}
    subject = themes.choose([], product, {**repo.DEFAULT_CONFIG}, PUBLISH)
    recent = [{"theme": "occasion", "headline": "جاهز للعيد", "hook": "العيد قريب"}]
    strategy = agents.create_strategy(product, repo.DEFAULT_CONFIG, {}, slot="rolling", position=0,
                                      subject=subject, recent_copy=recent)
    analyzer, copy, art = (json.loads(call["user"]) for call in calls)
    assert [o["key"] for o in analyzer["post_subject_options"]] == ["parent_tip", "kids_closet", "product_spotlight"]
    assert "subject_fit" in calls[0]["schema"]["required"] and "fitting_moments" in calls[0]["schema"]["required"]
    assert copy["recent_copy"] == recent and copy["posting_context"]["season"] == "winter"
    assert calls[1]["schema"]["properties"]["subject_key"]["enum"] == ["parent_tip", "kids_closet", "product_spotlight"]
    assert strategy["theme"] == "kids_closet" and strategy["post_subject"]["key"] == "kids_closet"
    assert art["post_subject_visual_hint"] == themes._BY_KEY["kids_closet"]["visual"]
    assert art["scene_en"] == "Set hanging at the front of an open wardrobe"
    # The comment question is placed before the product link when the caption lacks one.
    caption = strategy["caption_ar"]
    assert caption.index("أي لون تفضلون لطفلكم") < caption.index(URL)
    assert agents.deterministic_review(product, strategy, repo.DEFAULT_CONFIG) == []


def test_strategy_schema_plans_before_it_writes():
    keys = list(agents.strategy_schema(["a", "b"])["properties"])
    assert keys[:7] == ["angle", "subject_key", "subject_fit_en", "product_truth_en", "scene_en",
                        "headline_logic_en", "image_headline_ar"]
    assert keys.index("engagement_question_ar") < keys.index("cta_ar") < keys.index("caption_ar")
    assert agents.strategy_schema(["a", "b"])["required"] == keys
    assert agents.STRATEGY_SCHEMA["properties"]["subject_key"]["enum"] == ["none"]


@pytest.mark.parametrize("bait", ["اكتبوا نعم في التعليقات", "منشن صديقة تحتاجه", "شاركوا المنشور مع العائلة"])
def test_engagement_bait_is_blocked(bait):
    strategy = {"caption_ar": f"طقم جميل.\n{bait}\n{URL}", "offer_type": "none"}
    assert any("Engagement bait" in item for item in agents.deterministic_review({"url": URL}, strategy, {}))
    honest = {"caption_ar": f"طقم جميل.\nأي لون تختارون لطفلكم؟\n{URL}", "offer_type": "none"}
    assert agents.deterministic_review({"url": URL}, honest, {}) == []


def _review(**overrides):
    review = {"decision": "approve", "score": 96, "summary_en": "Good", "score_reasoning_en": "Good",
              "score_breakdown": {"product_fidelity": 98, "realism": 95, "geometry": 96, "text_logo_integrity": 98,
                                  "copy_factuality": 96},
              "source_product_differences": [], "arabic_errors": [], "visual_errors": [], "factual_risks": [],
              "strengths": [], "repair_instruction": "", "observed_image_text": [], "image_text_errors": [],
              "headline_logic_errors": [], "caption_logic_errors": []}
    review.update(overrides)
    return review


@pytest.mark.parametrize("field", ["headline_logic_errors", "caption_logic_errors"])
def test_reviewer_copy_logic_findings_reject_the_post(monkeypatch, field):
    monkeypatch.setattr(agents, "_response_json", lambda **kw: _review(**{field: ["Headline talks about rain"]}))
    product = {"url": URL, "images": [{"url": "https://s/p.png"}]}
    strategy = {"caption_ar": f"طقم.\n{URL}", "offer_type": "none", "image_copy": {"headline_ar": "h"}}
    result = agents.review_candidate(product, strategy, "data:image/png;base64,AA==", repo.DEFAULT_CONFIG, 1)
    assert result["decision"] == "reject" and result["score"] <= 59
    assert "Headline talks about rain" in result["factual_risks"]
    monkeypatch.setattr(agents, "_response_json", lambda **kw: _review())
    assert agents.review_candidate(product, strategy, "data:image/png;base64,AA==", repo.DEFAULT_CONFIG, 1)["decision"] == "approve"


def test_illogical_headline_gets_a_new_strategy_not_an_image_or_caption_repair(monkeypatch):
    store = "themes_" + uuid4().hex
    repo.save_config(store, {"enabled": True, "live_publish": False, "max_review_attempts": 3})
    product = {"id": "p1", "title": "Set", "url": URL, "price": 100, "images": [{"url": "https://s/p.png"}]}
    run = repo.create_run(store, store + ":t", "rolling", 1, {
        "local_date": "2026-11-26", "products": [product], "scheduled_for": ["2026-11-26T12:00:00Z"],
    })
    strategies = []

    def fake_strategy(product, config, learning, *, slot, position, subject=None, recent_copy=None):
        strategies.append({"subject": subject, "recent_copy": recent_copy})
        return {"theme": subject["key"], "visual_directions": ["d"], "image_headline_ar": f"عنوان {len(strategies)}",
                "image_copy": {"headline_ar": f"عنوان {len(strategies)}"}}

    reviews = iter([_review(decision="reject", score=40, headline_logic_errors=["Headline mentions rain; image is sunny"]),
                    _review()])
    monkeypatch.setattr(service, "create_strategy", fake_strategy)
    monkeypatch.setattr(service, "generate_candidate", Mock(return_value="draft"))
    monkeypatch.setattr(service, "review_candidate", Mock(side_effect=lambda *a, **k: next(reviews)))
    repair_copy, repair_image = Mock(), Mock()
    monkeypatch.setattr(service, "repair_strategy", repair_copy)
    monkeypatch.setattr(service, "repair_candidate", repair_image)
    monkeypatch.setattr(service, "data_url_bytes", Mock(return_value=(b"x", "image/png")))
    monkeypatch.setattr(service.shopify, "upload_file_bytes", Mock(return_value={"url": "https://s/u.png"}))
    first = service.prepare_one(run["id"])["post"]
    assert first["status"] == "rejected"
    repair_copy.assert_not_called()
    repair_image.assert_not_called()
    second = service.prepare_one(run["id"])["post"]
    assert second["status"] == "preview_ready" and len(strategies) == 2
    assert strategies[1]["recent_copy"][0] == {"headline": "عنوان 1",
                                               "rejected_because": ["Headline mentions rain; image is sunny"]}
    assert second["strategy"]["image_headline_ar"] == "عنوان 2"


# Real titles from the Irrakids catalog. The backpack is tagged "shoes" in Shopify.
SLIPPERS = {"title": "Spider-Man Slippers: Warm Plush, Closed Back", "product_type": "boys", "price": 100}
BACKPACK = {"title": "Unisex Everyday Backpack – Spacious, Durable & Comfortable", "product_type": "unisex",
            "tags": ["shoes", "Children's shoes"], "price": 100}
JACKET = {"title": "Cozy Kids' Hooded Winter Cotton Jacket", "product_type": "unisex", "tags": ["shoes"], "price": 100}


def test_subjects_that_cannot_fit_a_product_kind_are_never_offered():
    assert themes.product_kinds(SLIPPERS) == {"footwear"}
    assert themes.product_kinds(BACKPACK) == {"bag"}
    assert themes.product_kinds(JACKET) == set()  # tags are ignored
    assert themes.product_kinds({"title": "Bootcut jeans and baggy shirt"}) == set()
    config = {**themes.CONTENT_DEFAULTS, "brand_promises": PROMISES}
    for recent in ([], ["parent_tip"], ["parent_tip", "try_before_pay"]):
        slipper_options = [o["key"] for o in themes.choose(recent, SLIPPERS, config, PUBLISH)["options"]]
        bag_options = [o["key"] for o in themes.choose(recent, BACKPACK, config, PUBLISH)["options"]]
        assert "kids_closet" not in slipper_options
        assert "kids_closet" not in bag_options and "easy_exchange" not in bag_options
    assert "kids_closet" in [o["key"] for o in themes.choose(["parent_tip", "try_before_pay"], JACKET, config, PUBLISH)["options"]]


@pytest.mark.parametrize("draft, expected", [
    # Live headlines and benefit lines, 26-29 November 2026.
    ({"image_headline_ar": "بلوزة وجينز… انتهت حيرة التنسيق"}, "worn-out angle 'حيرة التنسيق'"),
    ({"image_headline_ar": "أنتم على الأريكة، والحذاء إليكم", "hook_ar": "اختاروا حذاءه من الأريكة"}, "'من الأريكة'"),
    ({"image_headline_ar": "حذاء الغد جاهز من الليلة"}, "'من الليلة'"),
    ({"image_headline_ar": "خزانة صغيرك، بلا حيرة تنسيق"}, "plural"),
    ({"image_headline_ar": "صندل", "caption_ar": "تسوّقي الحذاء هنا"}, "plural"),
    ({"image_headline_ar": "ضاق الحذاء؟ التوصيل سريع",
      "image_benefit_ar": "توصيل إلى جميع المدن المغربية خلال 24 إلى 48 ساعة"}, "product fact"),
    ({"theme": "light_humor", "image_headline_ar": "الحذاء جاهز",
      "caption_ar": "وللاطمئنان على المقاس، يمكنكم معاينته وتجربته عند الاستلام قبل الدفع."}, "try_before_pay promise"),
])
def test_copy_lint_catches_the_live_failure_patterns(draft, expected):
    assert any(expected in issue for issue in agents.copy_lint(draft)), agents.copy_lint(draft)


def test_copy_lint_checks_offer_posts_and_passes_clean_copy():
    offer = themes.dm_offer({"price": 299.99, "compare_at_price": 379.99}, OFFER_FUSHA, PUBLISH)
    live = {"theme": "dm_offer", "dm_offer": offer, "image_headline_ar": f"خصم {offer['total_percent']}٪ لطقم صغيركم",
            "caption_ar": f"ثلاث قطع.\nالسعر الحالي 299.99 درهم بدلاً من 379.99 درهم.\n\n{offer['offer_text_ar']}\n{URL}"}
    issues = agents.copy_lint(live)
    assert any("badge's percentage" in i for i in issues) and any("every price and percentage" in i for i in issues)
    blocked = "Instagram offer post states a price or percentage outside the computed offer text"
    assert blocked in agents.deterministic_review({"url": URL}, {**live, "offer_type": "dm_offer"}, {})
    # A model-written "25% off" next to the code's story could read as 25% off the sale price.
    stray = {**live, "image_headline_ar": "طقم الشتاء", "caption_ar": f"خصم 25٪ لكم.\n{offer['offer_text_ar']}\n{URL}"}
    assert blocked in agents.deterministic_review({"url": URL}, {**stray, "offer_type": "dm_offer"}, {})
    clean = {"theme": "dm_offer", "dm_offer": offer, "image_headline_ar": "طقم الشتاء بثلاث قطع لمتابعينا",
             "image_benefit_ar": "كنزة بقبعة وصديرية مبطنة وسروال",
             "caption_ar": f"خصم {offer['total_percent']}٪ لمتابعينا على طقم شتوي من ثلاث قطع.\n\n"
                           f"{offer['offer_text_ar']}\n\nأي مقاس تبحثون عنه؟\n{URL}"}
    assert agents.copy_lint(clean, OFFER_FUSHA) == []
    assert agents.deterministic_review({"url": URL}, {**clean, "offer_type": "dm_offer"}, {}) == []
    plural = {"theme": "try_before_pay", "image_headline_ar": "جرّبوا طقمها قبل الدفع",
              "image_benefit_ar": "بلوزة بأكمام طويلة وتنورة بالمربعات",
              "caption_ar": "يمكنكم معاينته وتجربته عند الاستلام قبل الدفع. لصغيرتكم ولطفلكم. راسلونا."}
    assert agents.copy_lint(plural, OFFER_FUSHA) == []


def test_a_flagged_draft_gets_one_targeted_rewrite_before_the_image(monkeypatch):
    calls = []
    drafts = iter([_copy_reply(image_headline_ar="خزانة صغيرك، بلا حيرة تنسيق"), _copy_reply()])

    def response(**kwargs):
        calls.append(kwargs)
        if kwargs["stage"] == "copy":
            return next(drafts)
        return {"analyzer": {"verified_facts": "Blue set"},
                "image_prompt": {"visual_directions": ["Wardrobe"], "rationale_en": "Scene"}}[kwargs["stage"]]

    monkeypatch.setattr(agents, "_response_json", response)
    product = {"title": "Set", "url": URL, "price": 100, "images": [{"url": "https://s/p.png"}]}
    subject = themes.choose([], product, {**repo.DEFAULT_CONFIG}, PUBLISH)
    strategy = agents.create_strategy(product, repo.DEFAULT_CONFIG, {}, slot="rolling", position=0, subject=subject)
    assert [call["stage"] for call in calls] == ["analyzer", "copy", "copy", "image_prompt"]
    retry = json.loads(calls[2]["user"])
    assert retry["rejected_draft"]["image_headline_ar"] == "خزانة صغيرك، بلا حيرة تنسيق"
    assert any("حيرة" in issue for issue in retry["fix_before_returning"])
    assert strategy["image_headline_ar"] == "طقم أزرق لكل يوم" and strategy["copy_lint"] == []
    assert strategy["copy_lint_first_draft"] and len(strategy["generation_stages"]) == 4


@pytest.mark.parametrize("follow", ["تابعونا لأفضل العروض", "Suivez-nous pour les meilleures offres", ""])
def test_follow_sticker_is_exact_operator_wording_on_every_poster(monkeypatch, follow):
    config = {**repo.DEFAULT_CONFIG, "image_follow_cta": follow}
    plain = agents._image_copy({"price": 100}, {"image_headline_ar": "طقم أزرق"}, config)
    offer = themes.dm_offer({"price": 140, "compare_at_price": 200}, OFFER_ON, PUBLISH)
    offered = agents._image_copy({"price": 140}, {"image_headline_ar": "طقم", "dm_offer": offer}, config)
    assert plain["follow_text"] == offered["follow_text"] == follow
    assert agents._image_copy({"price": 100}, {"image_headline_ar": "x"},
                              {**config, "image_text_mode": "none"})["follow_text"] == ""
    # The image model gets the sticker rule and the exact wording.
    monkeypatch.setattr(agents, "_download_source", lambda url: (b"img", "image/png"))
    seen = {}
    monkeypatch.setattr(agents, "_generate_openai_creative",
                        lambda source, mime, prompt, cfg: seen.setdefault("prompt", prompt) and _png())
    monkeypatch.setattr(agents, "_finalize_creative", lambda data_url: data_url)
    agents.generate_candidate({"title": "Set", "images": [{"url": "https://s/p.png"}]},
                              {"image_copy": plain}, "direction", 1, config)
    assert "follow us" in seen["prompt"] and "no Instagram or other platform logo" in seen["prompt"]
    if follow:
        assert follow in seen["prompt"]


def _png() -> str:
    return "data:image/png;base64,AA=="


@pytest.mark.parametrize("bad", [None, "x" * 41])
def test_follow_sticker_setting_is_validated(bad):
    with pytest.raises(ValueError):
        repo.save_config("themes_" + uuid4().hex, {"image_follow_cta": bad})


def test_comment_question_is_added_even_when_the_hook_is_rhetorical():
    strategy = {"engagement_question_ar": "أي لون تختارون؟",
                "caption_ar": f"هل يضيع الحذاء كل صباح؟\nحذاء بشريط لاصق.\nراسلونا للطلب.\n{URL}"}
    caption = agents._apply_engagement(strategy, {"url": URL})["caption_ar"]
    assert caption.index("أي لون تختارون؟") < caption.index(URL)
    done = {**strategy, "caption_ar": f"حذاء بشريط لاصق.\nأي مقاس تحتاجون؟\n{URL}"}
    assert agents._apply_engagement(done, {"url": URL})["caption_ar"] == done["caption_ar"]


# --- Moroccan Darija copy (2 Dec 2026) -------------------------------------------------

def test_copy_rules_ask_for_darija_by_default_and_fusha_on_request():
    darija = agents.copy_rules(repo.DEFAULT_CONFIG)
    assert repo.DEFAULT_CONFIG["copy_language"] == "darija"
    assert "natural Moroccan Darija, in Arabic letters" in darija and "no Darija" not in darija
    assert "Middle-Eastern dialect" in darija and "set cta_ar to an empty string" in darija
    fusha = agents.copy_rules({"copy_language": "fusha"})
    assert "Modern Standard Arabic (Fusha)" in fusha and "no Darija" in fusha
    assert "{style}" not in darija + fusha


@pytest.mark.parametrize("draft, expected", [
    ({"image_headline_ar": "هذا البوط دافي", "caption_ar": "بوط دافي."}, "Fusha words هذا"),
    ({"image_headline_ar": "بوط دافي", "caption_ar": "يمكنكم تختارو النمرة دابا."}, "Fusha words يمكنكم"),
    ({"image_headline_ar": "بوط دافي", "caption_ar": "البوط ده حلو كتير."}, "non-Moroccan dialect words ده، كتير"),
    ({"image_headline_ar": "بوط دافي", "caption_ar": "طلبي دابا لبنتك."}, "never singular"),
])
def test_darija_lint_flags_stiff_fusha_foreign_dialect_and_singular_address(draft, expected):
    issues = agents.copy_lint(draft, repo.DEFAULT_CONFIG)
    assert any(expected in issue for issue in issues), issues


def test_clean_darija_copy_passes_the_lint():
    clean = {"image_headline_ar": "بوط دافي لبرد الصباح", "image_benefit_ar": "بطانة ديال الصوف من الداخل",
             "caption_ar": "البرد بدا فالصباح، وهاد البوط فيه بطانة كتدفي الرجلين.\n"
                           "كيتسد بسحاب جانبي، ساهل يلبسو الصغار بوحدهم.\n"
                           "شنو النمرة اللي كيلبس وليدكم؟\nصيفطو لينا فالخاص باش تطلبو ولا تسولو على النمرة.\n" + URL}
    assert agents.copy_lint(clean, repo.DEFAULT_CONFIG) == []


def test_offer_post_keeps_only_the_offer_texts_dm_step():
    offer = themes.dm_offer({"price": 140, "compare_at_price": 200}, OFFER_ON, PUBLISH)
    cta = "صيفطو لينا تصويرة البوست فالخاص."
    draft = {"cta_ar": cta, "caption_ar": f"بوط دافي للبنات.\n\nشنو اللون اللي عجبكم؟\n{cta}\n{URL}"}
    result = agents._apply_dm_offer(draft, offer, {"url": URL})
    assert result["cta_ar"] == "" and cta not in result["caption_ar"]
    assert result["caption_ar"].count("صيفطو") == 1 and offer["offer_text_ar"] in result["caption_ar"]
    assert result["caption_ar"].index(offer["offer_text_ar"]) < result["caption_ar"].index(URL)
    # A DM line the model hides in the body is caught before any image is paid for.
    hidden = {"dm_offer": offer, "caption_ar": f"راسلونا باش تاخدو العرض.\n{offer['offer_text_ar']}\n{URL}"}
    assert any("already ends with the DM step" in issue for issue in agents.copy_lint(hidden, OFFER_ON))
    assert not any("DM step" in issue for issue in agents.copy_lint(
        {"dm_offer": offer, "caption_ar": f"بوط دافي.\n{offer['offer_text_ar']}\n{URL}"}, OFFER_ON))


def test_poster_text_is_printed_without_diacritics():
    assert agents.plain_arabic("تسوّق الآن") == "تسوق الآن"
    assert agents.plain_arabic("خِصم شدّه بـالحزام") == "خصم شده بالحزام"
    copy = agents._image_copy({"price": 100}, {"image_headline_ar": "بوط مُبطّن", "image_benefit_ar": "يُلبس بسهولة"},
                              {"image_cta_ar": "تسوّق الآن"})
    assert (copy["headline_ar"], copy["benefit_ar"], copy["cta_ar"]) == ("بوط مبطن", "يلبس بسهولة", "تسوق الآن")


def test_darija_sanitizer_keeps_darija_words_and_fusha_sanitizer_is_unchanged():
    draft = {"caption_ar": "دابا بزاف زوين ب199 درهم بدلاً من 299 درهم", "image_headline_ar": "بوط + جوارب"}
    darija = agents.sanitize_strategy(draft, repo.DEFAULT_CONFIG)
    assert darija["caption_ar"] == "دابا بزاف زوين ب199 درهم عوض 299 درهم"
    assert darija["image_headline_ar"] == "بوط وجوارب"
    fusha = agents.sanitize_strategy(draft, {"copy_language": "fusha"})
    assert "الآن" in fusha["caption_ar"] and "دابا" not in fusha["caption_ar"]


def test_saved_fusha_poster_wording_follows_the_darija_default_but_custom_wording_stays(monkeypatch):
    stored = {"old": {"image_cta_ar": "تسوّق الآن", "image_follow_cta": "تابعونا لأفضل العروض"},
              "mine": {"image_cta_ar": "اكتشفوا", "image_follow_cta": "Suivez-nous"},
              "fusha": {"copy_language": "fusha", "image_cta_ar": "تسوّق الآن", "image_follow_cta": "تابعونا لأفضل العروض"}}
    monkeypatch.setattr(repo.db, "get_app_setting", lambda store, key: stored.get(store))
    old = repo.get_config("old")
    assert (old["image_cta_ar"], old["image_follow_cta"]) == ("طلبو دابا", "تابعونا لأحسن العروض")
    mine = repo.get_config("mine")
    assert (mine["image_cta_ar"], mine["image_follow_cta"]) == ("اكتشفوا", "Suivez-nous")
    fusha = repo.get_config("fusha")
    assert (fusha["image_cta_ar"], fusha["image_follow_cta"]) == ("تسوّق الآن", "تابعونا لأفضل العروض")


def test_saved_30_november_instructions_upgrade_to_the_darija_defaults(monkeypatch):
    import hashlib
    from app.social_agent import settings
    for stage in ("copy", "reviewer"):
        assert len(settings.LEGACY_INSTRUCTION_SHA256[stage]) == 2
        assert "Fusha), never Darija" not in settings.PIPELINE_DEFAULTS[f"{stage}_instructions"]
    current = hashlib.sha256(settings.PIPELINE_DEFAULTS["copy_instructions"].encode("utf-8")).hexdigest()
    assert current not in settings.LEGACY_INSTRUCTION_SHA256["copy"]


@pytest.mark.parametrize("bad", ["english", "", None])
def test_copy_language_is_validated(bad):
    with pytest.raises(ValueError):
        repo.save_config("themes_" + uuid4().hex, {"copy_language": bad})


def test_reviewer_judges_darija_and_ignores_diacritics_and_trivial_marks(monkeypatch):
    seen = {}

    def response(**kwargs):
        seen.update(kwargs)
        return {"decision": "approve", "score": 95, "score_breakdown": {
            "product_fidelity": 98, "realism": 95, "geometry": 95, "text_logo_integrity": 98, "copy_factuality": 95}}

    monkeypatch.setattr(agents, "_response_json", response)
    strategy = {"caption_ar": f"بوط دافي.\n{URL}", "image_copy": {"headline_ar": "بوط دافي"}}
    review = agents.review_candidate({"url": URL}, strategy, _png(), repo.DEFAULT_CONFIG, 1)
    assert review["decision"] == "approve" and review["review_policy_version"] == "product-truth-v4-darija"
    system = seen["system"]
    assert "Moroccan Darija in Arabic letters by design; never ask for Fusha" in system
    assert "diacritics (shadda, harakat, tanween)" in system and "repeated wording" not in system
    assert "A background prop partly cut by the frame edge" in system
    agents.review_candidate({"url": URL}, strategy, _png(), {**repo.DEFAULT_CONFIG, "copy_language": "fusha"}, 1)
    assert "must be Modern Standard Arabic, not Darija" in seen["system"]


# --- Product family mix (2 Dec 2026) ---------------------------------------------------

def _ranked(title, season_score=100.0, inventory=10):
    return {"id": title, "title": title, "inventory": inventory,
            "ranking": {"season_score": season_score, "rotation_score": 100.0}}


def test_product_groups_read_the_title():
    from app.social_agent import shopify
    groups = {title: shopify.product_group({"title": title}) for title in (
        "Girls' Cozy Winter Boots", "Kids’ Cozy Cartoon Winter Slippers", "Classic Plaid Charm 3-Piece Outfit Set",
        "🌸 3 pieces Elegant Winter Girl Set – Soft Coat, Plaid Dress & Mini Bag 🌸", "Girls Elegant Ivory Tulle Dress",
        "Kids’ Classic Black Quilted Puffer Vest", "2026 New Children's Spine Relief School Backpack", "Wool Beanie",
        "Hello Kitty Pajamas")}
    assert list(groups.values()) == ["footwear", "footwear", "set", "set", "dress", "outerwear", "bag", "accessory",
                                     "sleepwear"]


def test_a_batch_takes_at_most_two_of_five_from_one_family_and_never_adds_off_season_items_for_variety():
    from app.social_agent import shopify
    ranked = ([_ranked(f"Winter Boots {i}") for i in range(6)] + [_ranked("Plaid Outfit Set"), _ranked("Puffer Jacket")]
              + [_ranked("Summer Sandals", season_score=5)] + [_ranked("Tulle Dress")])
    mixed = shopify.diversify(ranked, 5)
    first = [p["title"] for p in mixed[:5]]
    assert first == ["Winter Boots 0", "Winter Boots 1", "Plaid Outfit Set", "Puffer Jacket", "Tulle Dress"]
    assert len(mixed) == len(ranked) and {p["title"] for p in mixed} == {p["title"] for p in ranked}
    # With too few in-season families, the batch fills from the ranking instead of going off-season first.
    boots_only = [_ranked(f"Winter Boots {i}") for i in range(6)] + [_ranked("Summer Sandals", season_score=5)]
    assert [p["title"] for p in shopify.diversify(boots_only, 5)] == [f"Winter Boots {i}" for i in (0, 1, 2, 3, 4)] + [
        "Winter Boots 5", "Summer Sandals"]


def test_new_batches_use_the_family_mix(monkeypatch):
    ranked = [_ranked(f"Winter Boots {i}") for i in range(8)] + [_ranked("Fleece Pajamas"), _ranked("Wool Coat"),
                                                                  _ranked("Knit Dress")]
    for item in ranked:
        item.update(images=[{"url": "https://s/p.png"}], url=URL)
    monkeypatch.setattr(service, "catalog_preview", lambda store, limit=20: {
        "season": "winter", "products": ranked, "active_count": len(ranked), "eligible_count": len(ranked)})
    created = {}
    monkeypatch.setattr(service.repo, "get_run_by_key", lambda key: None)
    monkeypatch.setattr(service.repo, "create_run",
                        lambda store, key, slot, target, context: created.update(context=context) or {"id": "r"})
    when = datetime(2026, 12, 2, 12, 0)
    service._create_scheduled_run("irrakids", key="k", slot="rolling", local_day=when.date(),
                                  scheduled=[when] * 5)
    titles = [p["title"] for p in created["context"]["products"]]
    assert sum(title.startswith("Winter Boots") for title in titles) == 2
    assert {"Fleece Pajamas", "Wool Coat", "Knit Dress"} <= set(titles)
