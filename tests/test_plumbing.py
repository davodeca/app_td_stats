"""Gemini client, storage backends, configuration and the review prompt. No network."""
from __future__ import annotations

import base64
import io
import json

import httpx
import pytest
from PIL import Image

from app import extraction, review, services
from app.config import ConfigError, normalise_database_url
from app.gemini import GeminiClient, GeminiError
from app.storage import LocalStorage, StorageError


def client_for(handler) -> GeminiClient:
    return GeminiClient("test-key", "gemini-test", http=httpx.Client(transport=httpx.MockTransport(handler)))


def answer(payload) -> httpx.Response:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


def test_extract_sends_a_schema_bound_temperature_zero_request():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-goog-api-key")
        seen["body"] = json.loads(request.content)
        return answer({"screen_type": "other", "rows": []})

    result = client_for(handler).extract(b"png-bytes", "image/png", "transcribe", extraction.response_schema())
    assert result == {"screen_type": "other", "rows": []}
    assert seen["key"] == "test-key"
    assert "test-key" not in seen["url"]  # the key is a header, never part of a URL
    assert seen["url"].endswith("/models/gemini-test:generateContent")
    config = seen["body"]["generationConfig"]
    assert config["temperature"] == 0
    assert config["responseMimeType"] == "application/json"
    assert config["responseSchema"]["properties"]["rows"]["type"] == "ARRAY"
    part = seen["body"]["contents"][0]["parts"][0]["inline_data"]
    assert base64.b64decode(part["data"]) == b"png-bytes" and part["mime_type"] == "image/png"


@pytest.mark.parametrize("status, kind", [(429, "rate_limited"), (503, "network"), (400, "bad_response")])
def test_http_errors_become_typed_errors(status, kind):
    client = client_for(lambda request: httpx.Response(status, json={"error": {"message": "nope"}}))
    with pytest.raises(GeminiError) as caught:
        client.text("hello")
    assert caught.value.kind == kind
    assert "test-key" not in str(caught.value)


def test_network_failure_and_prose_answers_are_errors_not_crashes():
    def offline(request):
        raise httpx.ConnectError("no route")

    with pytest.raises(GeminiError) as caught:
        client_for(offline).text("hello")
    assert caught.value.kind == "network"
    with pytest.raises(GeminiError) as caught:
        client_for(lambda request: answer("Sure! Here is the table you asked for")).extract(b"x", "image/png", "t", {})
    assert caught.value.kind == "bad_response"  # prose is never parsed


def test_no_key_means_no_request():
    def forbidden(request):
        raise AssertionError("a request was sent without a key")

    client = GeminiClient("", "gemini-test", http=httpx.Client(transport=httpx.MockTransport(forbidden)))
    with pytest.raises(GeminiError) as caught:
        client.text("hello")
    assert caught.value.kind == "not_configured"


def test_no_model_name_means_no_request_either():
    def forbidden(request):
        raise AssertionError("a request was sent without a model name")

    client = GeminiClient("test-key", "", http=httpx.Client(transport=httpx.MockTransport(forbidden)))
    assert not client.ready
    with pytest.raises(GeminiError) as caught:
        client.text("hello")
    assert caught.value.kind == "not_configured" and "GEMINI_MODEL" in str(caught.value)


def test_the_two_passes_are_independent_requests(fixtures):
    data = (fixtures / "history_1.png").read_bytes()
    item = services.Prepared("image", services.sha256_hex(data), data, "image/png", None,
                             Image.open(io.BytesIO(data)).convert("RGB"), "File 1")

    class Recorder:
        def __init__(self):
            self.calls = []

        def extract(self, image_bytes, mime_type, instruction, schema):
            self.calls.append((image_bytes, mime_type, instruction))
            return {}

    recorder = Recorder()
    services.run_pass(recorder, item, 1)
    services.run_pass(recorder, item, 2)
    first, second = recorder.calls
    assert first[0] == data  # pass 1 reads the uploaded bytes
    assert second[0] != data and Image.open(io.BytesIO(second[0])).size == (2400, 1350)  # pass 2: resampled copy
    assert second[2].startswith(extraction.SECOND_READER_NOTE)
    assert extraction.EXTRACTION_INSTRUCTION in first[2] and extraction.EXTRACTION_INSTRUCTION in second[2]


def test_local_storage_round_trip(tmp_path):
    storage = LocalStorage(tmp_path / "captures")
    storage.put("sub1/abc.png", b"image-bytes", "image/png")
    assert storage.get("sub1/abc.png") == b"image-bytes"
    storage.delete("sub1/abc.png")
    storage.delete("sub1/abc.png")  # deleting twice is fine
    with pytest.raises(StorageError):
        storage.get("sub1/abc.png")
    with pytest.raises(StorageError):
        storage.put("../outside.png", b"x", "image/png")


def test_database_url_must_be_postgres():
    assert normalise_database_url("postgres://u:p@host/db") == "postgresql+psycopg://u:p@host/db"
    assert normalise_database_url("postgresql://u:p@host/db?sslmode=require") == (
        "postgresql+psycopg://u:p@host/db?sslmode=require"
    )
    for bad in ("sqlite:///local.db", "mysql://u@host/db", ""):
        with pytest.raises(ConfigError):
            normalise_database_url(bad)


def test_review_prompt_carries_the_rules_and_only_compact_json():
    payload = review.build_review_payload("Week 3", [{"name": "David", "return_pct": "0.24"}])
    prompt = review.build_prompt(payload)
    for rule in ("under 250 words", "no investment advice", "not enough data", "Comment only on what the numbers show"):
        assert rule.lower() in prompt.lower()
    assert prompt.endswith('{"week":"Week 3","players":[{"name":"David","return_pct":"0.24"}]}')

    class Echo:
        def text(self, prompt, patient=False, timeout=None):
            self.seen = (patient, timeout)
            return "review text"

    echo = Echo()
    assert review.generate_review(echo, payload) == "review text"
    # Written in a background job: it may wait out a busy model, and for longer than a page could.
    assert echo.seen == (True, review.CALL_TIMEOUT)
