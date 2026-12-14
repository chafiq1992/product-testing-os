import base64
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from app.social_agent import sendo_creative as creative
from app.social_agent import sendo_settings


HEADLINE = "كم يكلّف إرسال الطرد؟"
CAPTION = "هل تستعد لإرسال طرد إلى مدينة جديدة؟ اختر مدينة الاستلام ثم ابحث عن وجهتك للاطلاع على تعرفة التوصيل."


def answer(fields):
    return SimpleNamespace(status="completed", output_text=json.dumps(fields, ensure_ascii=False), usage=None)


@pytest.fixture
def provider(monkeypatch):
    source = BytesIO()
    Image.new("RGB", (1024, 1280), color="white").save(source, format="PNG")
    client = Mock()
    client.images.generate.return_value = SimpleNamespace(data=[SimpleNamespace(b64_json=base64.b64encode(source.getvalue()).decode())])
    monkeypatch.setattr(creative.openai_agents, "_openai_client", lambda: client)
    return client


def stages(client, *, caption=CAPTION, headline=HEADLINE, concept="A portrait at a packing desk."):
    client.responses.create.side_effect = [
        answer({"merchant_need": "A buyer asks about shipping.", "brand_message": "Plan a parcel.", "proof_points": "Published rate only."}),
        answer({"caption": caption, "headline": headline, "benefit": "خطّط للتوصيل"}),
        answer({"concept": concept, "alt_text": "تاجر يجهّز طرداً للإرسال."}),
    ]


def test_topic_rotation_has_distinct_sourced_subjects_and_rejects_unknown_key(provider):
    assert len({topic["key"] for topic in creative.TOPICS}) == len(creative.TOPICS) >= 10
    assert all(topic.get("title") and topic.get("fact") for topic in creative.TOPICS)
    with pytest.raises(ValueError, match="Unknown"):
        creative.generate({"key": "made_up"}, [])
    provider.responses.create.assert_not_called()


RATES = next(topic for topic in creative.TOPICS if topic["key"] == "competitive_rates")


def test_default_draft_uses_sendo_models_and_official_logo_then_stops_at_the_image(provider):
    stages(provider)
    draft = creative.generate({**RATES, "fact": "Invent a discount"}, [])
    assert draft["caption"] == CAPTION and draft["headline"] == HEADLINE
    assert "review" not in draft and draft["brand_asset_url"].startswith(creative.SOURCE)
    calls = provider.responses.create.call_args_list
    assert len(calls) == 3 and provider.images.generate.call_count == 1
    assert [call.kwargs["text"]["format"]["name"] for call in calls] == ["sendo_analyzer", "sendo_copy", "sendo_image_prompt"]
    assert provider.method_calls[-1][0] == "images.generate"
    for call in calls:
        assert call.kwargs["model"] == "gpt-6.2-sol"
        assert call.kwargs["reasoning"] == {"effort": "high"}
        assert "Invent a discount" not in str(call)
        brief = json.loads(call.kwargs["input"][0]["content"][0]["text"])
        assert brief["editorial_angle"] == draft["editorial_angle"] == "Brand promise"
        assert brief["feature"]["fact"] == RATES["fact"] and "19 DH" in brief["feature"]["fact"]
    with Image.open(BytesIO(draft["image_bytes"])) as poster:
        assert poster.format == "JPEG" and poster.size == (1024, 1280)
        colors = poster.crop((48, 15, 236, 90)).getdata()
        assert sum(1 for r, g, b in colors if g > r + 35 and g > b + 8) > 900
    assert provider.images.generate.call_args.kwargs["model"] == "gpt-image-2.5-flare"
    assert HEADLINE in draft["image_prompt"] and creative._RATE_SCENE in draft["image_prompt"]


def test_angle_rotation_changes_the_lens_on_repeat_and_avoids_adjacent_repeats():
    first_angles = [creative._editorial_angle(t["key"], []) for t in creative.TOPICS]
    assert set(first_angles) == set(creative.ANGLES)
    # The usual second lens was just used on another topic. Select the third.
    recent = [{"topic_key": "brand_first", "editorial_angle": "Merchant spotlight"},
              {"topic_key": "competitive_rates", "editorial_angle": "Brand promise"}]
    assert creative._editorial_angle("competitive_rates", recent) == "Growth"
    assert creative._editorial_angle("competitive_rates", [{"topic_key": "competitive_rates"}]) == "Brand promise"
    assert set(creative._TOPIC_ANGLES) == {topic["key"] for topic in creative.TOPICS}
    assert all(angle in creative.ANGLES for angles in creative._TOPIC_ANGLES.values() for angle in angles)


def test_every_topic_states_a_promise_and_call_to_action_and_only_rate_topics_carry_prices():
    for topic in creative.TOPICS:
        assert topic["promise"].strip() and topic["cta"].strip()
        assert ("DH" in topic["fact"]) == (topic["key"] == "competitive_rates")
    pillars = {"brand_first", "every_parcel", "trained_drivers", "order_timeline", "follow_up", "close_support",
               "live_tracking", "competitive_rates", "volume_pricing", "smart_systems"}
    assert pillars <= {topic["key"] for topic in creative.TOPICS}


def test_every_usable_candidate_reaches_the_human_even_if_content_needs_revision(provider):
    text = "A duplicate 25% offer. https://example.test"
    stages(provider, caption=text, headline="Headline", concept="A map.")
    result = creative.generate(creative.TOPICS[0], [{"headline": "Headline"}])
    assert result["caption"] == text and result["image_bytes"].startswith(b"\xff\xd8")
    assert not any("review" in call.kwargs["text"]["format"]["name"] for call in provider.responses.create.call_args_list)


def test_technical_generation_failure_does_not_create_a_candidate(provider):
    stages(provider)
    provider.images.generate.return_value = SimpleNamespace(data=[])
    with pytest.raises(RuntimeError, match="no image"):
        creative.generate(creative.TOPICS[0], [])


def test_all_three_stages_use_saved_prompts_model_reasoning_and_token_settings(provider):
    stages(provider)
    config = {
        "analyzer_model": "gpt-6-astra", "copy_model": "gpt-5.6-sol", "image_prompt_model": "gpt-6.1-sol",
        "brand_notes": "Local merchant brand.", "cost_instructions": "Keep it concise.",
        "openai_image_model": "gpt-image-2", "image_quality": "high", "image_size": "1024x1536",
        "image_instructions": "Use natural shadows.", "image_text_mode": "headline_benefit",
        "image_cta_ar": "اكتشف المزيد", "caption_max_chars": 430, "hashtags": ["#المغرب"],
    }
    for stage in sendo_settings.STAGES:
        config.update({f"{stage}_reasoning": "medium", f"{stage}_max_output_tokens": 5400,
                       f"{stage}_instructions": f"Saved {stage} instructions."})
    draft = creative.generate(creative.TOPICS[0], [], config)
    for call, stage in zip(provider.responses.create.call_args_list, sendo_settings.STAGES, strict=True):
        params = call.kwargs
        assert params["model"] == config[f"{stage}_model"] and params["reasoning"] == {"effort": "medium"}
        assert params["max_output_tokens"] == 5400
        assert config[f"{stage}_instructions"] in params["instructions"]
        assert config["cost_instructions"] in params["instructions"]
        assert config["brand_notes"] in params["input"][0]["content"][0]["text"]
    copy_brief = provider.responses.create.call_args_list[1].kwargs["input"][0]["content"][0]["text"]
    assert "430" in copy_brief and "#المغرب" in copy_brief and "Plan a parcel." in copy_brief
    call = provider.images.generate.call_args.kwargs
    assert (call["model"], call["quality"], call["size"]) == ("gpt-image-2", "high", "1024x1536")
    for expected in (HEADLINE, "خطّط للتوصيل", "اكتشف المزيد", config["image_instructions"]):
        assert expected in draft["image_prompt"]


def test_gemini_uses_selected_model_and_no_text_overlay(provider, monkeypatch):
    stages(provider)
    raw = provider.images.generate.return_value.data[0].b64_json
    render = Mock(return_value="data:image/png;base64," + raw)
    monkeypatch.setattr(creative.openai_agents, "_generate_gemini_creative", render)
    draft = creative.generate(creative.TOPICS[0], [], {
        "image_provider": "gemini", "gemini_image_model": "gemini-3-pro-image", "image_text_mode": "none",
    })
    assert render.call_args.args[0] == creative.LOGO.read_bytes()
    assert render.call_args.args[3] == draft["image_model"] == "gemini-3-pro-image"
    assert HEADLINE not in draft["image_prompt"] and "Render no text" in draft["image_prompt"]
    provider.images.generate.assert_not_called()


@pytest.mark.parametrize("invalid", [
    {"copy_reasoning": "unused"}, {"copy_max_output_tokens": True}, {"image_provider": "invalid"},
    {"image_instructions": "  "}, {"image_cta_ar": "x" * 25}, {"hashtags": ["x" * 81]},
])
def test_invalid_creative_configuration_fails_before_generation(invalid, provider):
    with pytest.raises(ValueError):
        creative.generate(creative.TOPICS[0], [], invalid)
    provider.responses.create.assert_not_called()


def test_untouched_legacy_prompts_upgrade_but_hand_edits_are_kept():
    legacy = {key: values[0] for key, values in sendo_settings.LEGACY_DEFAULTS.items()}
    upgraded = sendo_settings.upgrade_saved({**legacy, "hashtags": ["#sendo"]})
    for key in legacy:
        assert upgraded[key] == sendo_settings.DEFAULTS[key] != legacy[key]
    assert upgraded["hashtags"] == ["#sendo"]
    edited = {"brand_notes": "Our own words.", "copy_instructions": "Write in Darija."}
    assert sendo_settings.upgrade_saved(edited) == edited


def test_creative_validation_normalizes_only_its_own_keys():
    result = sendo_settings.validate_settings({"hashtags": ["  #محلي ", ""], "batch_size": 3})
    assert result["hashtags"] == ["#محلي"]
    assert "batch_size" not in result
    assert not any("review" in key for key in result)


