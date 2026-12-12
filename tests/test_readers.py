"""The second reader (Groq), who reads which pass, and players' own encrypted keys. No network."""
from __future__ import annotations

import base64
import io
import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image

from app import extraction, keys, services
from app.config import get_settings
from app.gemini import GeminiError
from app.groq import MAX_IMAGE_B64, GroqClient, GroqError, classify_429, fit_image, json_schema


def groq_with(handler) -> GroqClient:
    return GroqClient("test-key", "vendor/vision-model", http=httpx.Client(transport=httpx.MockTransport(handler)),
                      sleep=lambda s: None)


def answer(content: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


def test_schema_becomes_plain_json_schema():
    converted = json_schema(extraction.response_schema())
    text = json.dumps(converted)
    assert "nullable" not in text and '"STRING"' not in text and '"OBJECT"' not in text
    assert json_schema({"type": "STRING", "nullable": True}) == {"type": ["string", "null"]}
    assert json_schema({"type": "STRING", "enum": ["a"], "nullable": True}) == {"type": ["string", "null"], "enum": ["a", None]}


def test_extract_sends_one_image_at_temperature_zero_with_the_key_in_a_header():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers["authorization"]
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return answer('{"screen_type": "other"}')

    result = groq_with(handler).extract(b"\x89PNG fake", "image/png", "Read it.", {"type": "OBJECT"})
    assert result == {"screen_type": "other"}
    body = seen["body"]
    assert seen["auth"] == "Bearer test-key" and "test-key" not in seen["url"]
    assert body["temperature"] == 0 and body["model"] == "vendor/vision-model"
    parts = body["messages"][0]["content"]
    assert parts[0] == {"type": "text", "text": "Read it."}
    assert parts[1]["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(b"\x89PNG fake").decode()
    assert body["response_format"]["type"] == "json_schema" and body["response_format"]["json_schema"]["strict"] is False


def test_a_model_without_json_schema_is_asked_again_in_json_mode():
    formats = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        formats.append(body["response_format"]["type"])
        if body["response_format"]["type"] == "json_schema":
            return httpx.Response(400, json={"error": {"message": "This model does not support response format `json_schema`"}})
        assert "JSON Schema" in body["messages"][0]["content"][0]["text"]
        return answer('{"rows": []}')

    assert groq_with(handler).extract(b"img", "image/png", "Read.", {"type": "OBJECT"}) == {"rows": []}
    assert formats == ["json_schema", "json_object"]


@pytest.mark.parametrize("status, payload, kind", [
    (429, {"error": {"message": "Rate limit reached for model on requests per day (RPD): Limit 1000"}}, "quota_exhausted"),
    (401, {"error": {"message": "Invalid API Key"}}, "not_configured"),
    (404, {"error": {"message": "The model `x` does not exist", "code": "model_not_found"}}, "model_not_found"),
    (503, {}, "network"),
])
def test_errors_keep_the_reading_codes_kinds(status, payload, kind):
    client = groq_with(lambda request: httpx.Response(status, json=payload))
    with pytest.raises(GeminiError) as caught:  # a GroqError is a GeminiError: one except clause for both
        client.extract(b"img", "image/png", "Read.", {"type": "OBJECT"})
    assert caught.value.kind == kind and isinstance(caught.value, GroqError)


def test_a_per_minute_limit_is_waited_out():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "2"}, json={"error": {"message": "per minute (RPM)"}})
        return answer("{}")

    waits = []
    client = groq_with(handler)
    client.on_wait = lambda seconds, reason: waits.append(seconds)
    assert client.extract(b"img", "image/png", "Read.", {"type": "OBJECT"}) == {}
    assert waits == [3.0] and classify_429(httpx.Response(429, json={})).kind == "rate_limited"


def test_large_images_are_made_small_enough_and_small_ones_are_left_alone():
    small = b"tiny"
    assert fit_image(small, "image/png") == (small, "image/png")
    noisy = Image.effect_noise((2200, 2200), 120).convert("RGB")
    out = io.BytesIO()
    noisy.save(out, "PNG")
    data, mime = fit_image(out.getvalue(), "image/png")
    assert len(out.getvalue()) * 4 // 3 > MAX_IMAGE_B64  # the test image really is too big as it is
    assert mime == "image/jpeg" and len(data) * 4 // 3 < MAX_IMAGE_B64


def test_pass_one_prefers_gemini_pass_two_groq_and_own_keys_go_first():
    gemini = SimpleNamespace(provider="gemini")
    groq = SimpleNamespace(provider="groq")
    readers = [services.Reader(gemini), services.Reader(groq), services.Reader(groq, own_key_id=7)]
    first = [(r.provider, r.shared) for r in services.reader_order(readers, 1)]
    second = [(r.provider, r.shared) for r in services.reader_order(readers, 2)]
    assert first == [("gemini", True), ("groq", False), ("groq", True)]
    assert second == [("groq", False), ("groq", True), ("gemini", True)]
    assert readers[2].name == "Groq (own key)"


def test_own_keys_are_encrypted_and_need_the_servers_secret():
    settings = replace(get_settings(), key_encryption_secret="a-long-random-test-secret")
    token = keys.encrypt(settings, "gsk_example_123")
    assert "gsk_example_123" not in token
    assert keys.decrypt(settings, token) == "gsk_example_123"
    assert keys.decrypt(replace(settings, key_encryption_secret="another-secret"), token) is None
    without = replace(settings, key_encryption_secret="")
    assert not keys.can_store(without) and keys.decrypt(without, token) is None
    with pytest.raises(keys.KeyProblem, match="KEY_ENCRYPTION_SECRET"):
        keys.encrypt(without, "x")


def test_pasted_keys_are_cleaned_and_odd_ones_refused():
    assert keys.clean("groq", "  gsk_abc  \n") == "gsk_abc"
    for bad, message in (("", "Paste your Groq key."), ("two words", "does not look like"), ("ключ", "does not look like")):
        with pytest.raises(keys.KeyProblem, match=message):
            keys.clean("groq", bad)
    with pytest.raises(keys.KeyProblem, match="Choose Gemini or Groq."):
        keys.clean("openai", "sk-1")


def test_a_key_check_explains_what_went_wrong():
    settings = replace(get_settings(), gemini_model="gemini-test", groq_model="vendor/vision-model")
    refused = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(401, json={})))
    with pytest.raises(keys.KeyProblem, match="Groq did not accept this key"):
        keys.check("groq", "gsk_wrong", settings, http=refused)
    with pytest.raises(keys.KeyProblem, match="Gemini did not accept this key"):
        keys.check("gemini", "AI-wrong", settings, http=refused)
    fine = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})))
    keys.check("groq", "gsk_right", settings, http=fine)
    with pytest.raises(keys.KeyProblem, match="no Groq model set"):
        keys.check("groq", "gsk_right", replace(settings, groq_model=""), http=fine)
