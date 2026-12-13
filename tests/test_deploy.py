"""Things a deploy depends on: provider quirks, rate limits, background reading, the preflight."""
from __future__ import annotations

import io
import threading
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from app import doctor, quality, seed, services
from app.config import ConfigError, get_settings
from app.db import get_engine
from app.gemini import GeminiClient, GeminiError, classify_429
from app.models import Capture, Extraction, Player, Submission, Week, utcnow
from app.storage import S3Storage, StorageError
from tests.conftest import WEEK_END, WEEK_START, load_pass

PER_MINUTE_429 = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [
    {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
        {"quotaId": "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"}]},
    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "23s"},
]}}
PER_DAY_429 = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "details": [
    {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [
        {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "40s"},
]}}
GOOD = {"candidates": [{"content": {"parts": [{"text": "{\"rows\": []}"}]}}]}


def scripted_client(responses, waits):
    """A client whose transport plays `responses` in order and records every wait."""
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        status, body = queue.pop(0)
        return httpx.Response(status, json=body)

    return GeminiClient("key", "gemini-test", http=httpx.Client(transport=httpx.MockTransport(handler)),
                        sleep=waits.append)


# -- Gemini rate limits ------------------------------------------------------

def test_per_minute_limit_is_waited_out_using_googles_retry_delay():
    waits, notes = [], []
    client = scripted_client([(429, PER_MINUTE_429), (429, PER_MINUTE_429), (200, GOOD)], waits)
    client.on_wait = lambda seconds, reason: notes.append(reason)
    assert client.extract(b"x", "image/png", "read", {}) == {"rows": []}
    assert waits == [24.0, 24.0]  # the 23s Google asked for, plus one
    assert notes == ["the model's per-minute limit"] * 2


def test_daily_quota_is_not_waited_for():
    waits = []
    client = scripted_client([(429, PER_DAY_429)], waits)
    with pytest.raises(GeminiError) as caught:
        client.extract(b"x", "image/png", "read", {})
    assert caught.value.kind == "quota_exhausted" and waits == []
    assert "midnight Pacific" in str(caught.value)


def test_waiting_gives_up_after_three_tries_and_never_exceeds_a_minute():
    waits = []
    slow = {"error": {"details": [{"@type": "x/google.rpc.RetryInfo", "retryDelay": "300s"}]}}
    client = scripted_client([(429, slow)] * 4, waits)
    with pytest.raises(GeminiError) as caught:
        client.extract(b"x", "image/png", "read", {})
    assert caught.value.kind == "rate_limited"
    assert waits == [65.0, 65.0, 65.0]


def test_brief_outage_is_retried_but_a_page_request_never_waits():
    waits = []
    client = scripted_client([(503, {}), (200, GOOD)], waits)
    assert client.extract(b"x", "image/png", "read", {}) == {"rows": []}
    assert waits == [4.0]
    waits.clear()
    client = scripted_client([(429, PER_MINUTE_429)], waits)
    with pytest.raises(GeminiError):
        client.text("write the review")  # runs inside a page load: fail now, show the quiet notice
    assert waits == []


def test_429_without_details_is_treated_as_a_per_minute_limit():
    error = classify_429({})
    assert error.kind == "rate_limited" and error.retry_after is None


def test_unknown_model_is_named_as_such():
    client = scripted_client([(404, {"error": {"message": "models/x is not found"}})], [])
    with pytest.raises(GeminiError) as caught:
        client.extract(b"x", "image/png", "read", {})
    assert caught.value.kind == "model_not_found" and "GEMINI_MODEL" in str(caught.value)


# -- Gemini key and model check (no generation quota) ------------------------

def model_client(handler) -> GeminiClient:
    return GeminiClient("key", "gemini-9-flash", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_check_model_accepts_a_real_model():
    def handler(request):
        assert request.url.path.endswith("/models/gemini-9-flash") and request.headers["x-goog-api-key"] == "key"
        return httpx.Response(200, json={"name": "models/gemini-9-flash", "supportedGenerationMethods": ["generateContent"]})

    ok, detail = model_client(handler).check_model()
    assert ok and "gemini-9-flash" in detail


def test_check_model_lists_usable_flash_models_when_the_name_is_wrong():
    def handler(request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"models": [
                {"name": "models/gemini-9-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-10-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-10-pro", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/text-embedding-7", "supportedGenerationMethods": ["embedContent"]},
            ]})
        return httpx.Response(404, json={"error": {"message": "not found"}})

    ok, detail = model_client(handler).check_model()
    assert not ok
    assert "does not exist" in detail
    assert "gemini-10-flash, gemini-9-flash-lite" in detail and "pro" not in detail


def test_check_model_reports_a_rejected_key_without_echoing_it():
    ok, detail = model_client(lambda request: httpx.Response(400, json={"error": {"message": "API key not valid"}})).check_model()
    assert not ok and "GEMINI_API_KEY" in detail and "key" not in detail.replace("GEMINI_API_KEY", "").replace("new key", "")


# -- S3-compatible storage, against a local stand-in bucket -------------------

class FakeBucket(BaseHTTPRequestHandler):
    """Just enough of S3 to see exactly what boto3 sends to a non-AWS endpoint."""
    protocol_version = "HTTP/1.1"
    objects: dict = {}
    requests: list = []

    def log_message(self, *args):
        pass

    def _reply(self, status, body=b"", content_type="application/xml"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _record(self):
        path = self.path.split("?")[0]
        type(self).requests.append((self.command, path, {k.lower(): v for k, v in self.headers.items()}))
        return path

    def do_PUT(self):
        path = self._record()
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if "forbidden" in path:
            return self._reply(403, b"<Error><Code>AccessDenied</Code><Message>no</Message></Error>")
        type(self).objects[path] = body
        self._reply(200)

    def do_GET(self):
        path = self._record()
        if path in type(self).objects:
            return self._reply(200, type(self).objects[path], "application/octet-stream")
        self._reply(404, b"<Error><Code>NoSuchKey</Code><Message>missing</Message></Error>")

    def do_DELETE(self):
        type(self).objects.pop(self._record(), None)
        self._reply(204)


@pytest.fixture
def bucket():
    FakeBucket.objects, FakeBucket.requests = {}, []
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeBucket)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    settings = replace(
        get_settings(), storage_backend="s3", s3_endpoint_url=f"http://127.0.0.1:{server.server_port}/",
        s3_bucket="captures", s3_access_key_id="id", s3_secret_access_key="secret", s3_region="auto",
    )
    yield S3Storage(settings)
    server.shutdown()
    server.server_close()


def test_s3_round_trip_in_the_form_r2_and_supabase_accept(bucket):
    payload = bytes(range(256)) * 40
    bucket.put("sub7/abc.png", payload, "image/png")
    assert bucket.get("sub7/abc.png") == payload
    bucket.delete("sub7/abc.png")
    with pytest.raises(StorageError) as caught:
        bucket.get("sub7/abc.png")
    assert "missing" in str(caught.value)

    method, path, headers = FakeBucket.requests[0]
    assert (method, path) == ("PUT", "/captures/sub7/abc.png")  # path-style: bucket in the path, not the host
    assert FakeBucket.objects == {}
    # The body must be the plain bytes. boto3's default checksum trailers
    # (aws-chunked) are what several S3-compatible stores reject.
    assert "aws-chunked" not in headers.get("content-encoding", "")
    assert "x-amz-trailer" not in headers
    assert headers["content-type"] == "image/png"
    assert headers["authorization"].startswith("AWS4-HMAC-SHA256")


def test_s3_errors_become_messages_a_player_can_act_on(bucket):
    with pytest.raises(StorageError) as caught:
        bucket.put("forbidden/x.png", b"x", "image/png")
    message = str(caught.value)
    assert "AccessDenied" in message and "object read and write" in message
    assert "secret" not in message


def test_s3_settings_are_checked_before_anything_is_contacted():
    incomplete = replace(get_settings(), storage_backend="s3", s3_endpoint_url="", s3_bucket="captures",
                         s3_access_key_id="id", s3_secret_access_key="")
    with pytest.raises(ConfigError) as caught:
        S3Storage(incomplete)
    assert "S3_ENDPOINT_URL" in str(caught.value) and "S3_SECRET_ACCESS_KEY" in str(caught.value)
    with pytest.raises(ConfigError):
        S3Storage(replace(incomplete, s3_endpoint_url="account.r2.cloudflarestorage.com", s3_secret_access_key="s"))


# -- Database connection options ----------------------------------------------

def test_engine_is_safe_for_pooled_connection_strings(monkeypatch):
    """Neon and Supabase hand out PgBouncer URLs; server-side prepared statements break there."""
    import sqlalchemy

    captured = {}
    monkeypatch.setattr("app.db.create_engine", lambda url, **kwargs: captured.update(url=url, **kwargs) or "engine")
    monkeypatch.setattr("app.db.get_settings", lambda: replace(get_settings(), database_url="postgres://u:p@h/db"))
    get_engine.cache_clear()
    try:
        assert get_engine() == "engine"
    finally:
        get_engine.cache_clear()
    assert captured["url"] == "postgresql+psycopg://u:p@h/db"
    assert captured["connect_args"] == {"connect_timeout": 15, "prepare_threshold": None}
    assert captured["pool_pre_ping"] is True
    assert sqlalchemy.__version__  # the real create_engine is untouched outside this test


# -- Reading progress -----------------------------------------------------------

def stored_submission(passes_per_capture, reading=None) -> Submission:
    submission = Submission(id=1, player_id=1, week_id=1, end_equity=Decimal("100244"), notes="")
    submission.player = Player(id=1, name="David", accent_color="p1", start_equity=Decimal("100000"))
    submission.week = Week(id=1, season_id=1, week_start=WEEK_START, week_end=WEEK_END)
    for number, count in enumerate(passes_per_capture, 1):
        capture = Capture(id=number, kind="image", stored_path=f"sub1/{number}.png", sha256=str(number), frame_index=None)
        capture.extractions = [
            Extraction(pass_no=n, raw_json=load_pass("history_2.pass1.json"), model="fixture") for n in range(1, count + 1)
        ]
        submission.captures.append(capture)
    submission.checks = {"reading": reading} if reading else None
    return submission


def state(name, age_seconds=0, error=""):
    return {"state": name, "error": error, "note": "", "updated_at": (utcnow() - timedelta(seconds=age_seconds)).isoformat()}


def test_reading_progress_counts_what_is_actually_stored():
    progress = services.reading_progress(stored_submission([2, 1, 0], state("running")), job_alive=True)
    assert (progress.state, progress.done, progress.total) == ("running", 3, 6)
    assert not progress.finished


def test_reading_is_finished_only_when_every_pass_is_stored():
    assert services.reading_progress(stored_submission([2, 2], state("done"))).finished
    # Marked done, but a pass is missing: never show a half-read table as complete.
    half = services.reading_progress(stored_submission([2, 1], state("done")))
    assert half.state == "failed" and not half.finished
    # An older draft with no recorded state is judged purely by its passes.
    assert services.reading_progress(stored_submission([2, 2])).finished
    assert services.reading_progress(stored_submission([2, 0])).state == "failed"


def test_a_job_that_died_is_reported_as_stalled_not_as_reading_forever():
    restarted = services.reading_progress(stored_submission([2, 0], state("running")), job_alive=False)
    assert restarted.state == "stalled" and "restarted" in restarted.error
    silent = services.reading_progress(
        stored_submission([2, 0], state("running", age_seconds=services.READING_STALE_SECONDS + 5)), job_alive=None)
    assert silent.state == "stalled"


def test_a_failure_keeps_its_explanation():
    progress = services.reading_progress(stored_submission([2, 1], state("failed", error="The Gemini daily quota is used up.")))
    assert progress.state == "failed" and progress.error == "The Gemini daily quota is used up."


def test_stored_capture_can_be_loaded_back_for_a_retry(fixtures, tmp_path):
    from app.storage import LocalStorage

    data = (fixtures / "history_1.png").read_bytes()
    storage = LocalStorage(tmp_path)
    storage.put("sub1/abc.png", data, "image/png")
    capture = Capture(id=1, kind="image", stored_path="sub1/abc.png", sha256=services.sha256_hex(data), frame_index=None)
    item = services.load_capture(storage, capture)
    assert item.data == data and item.mime_type == "image/png" and item.image.size == (1600, 900)


# -- Preflight ------------------------------------------------------------------

def with_settings(monkeypatch, **changes):
    settings = replace(get_settings(), **changes)
    monkeypatch.setattr(doctor, "get_settings", lambda: settings)
    return settings


def test_preflight_explains_a_missing_or_wrong_database_url(monkeypatch):
    with_settings(monkeypatch, database_url="")
    check = doctor.check_database()
    assert check.status == doctor.FAIL and "DATABASE_URL is not set" in check.detail and "Neon" in check.fix
    with_settings(monkeypatch, database_url="sqlite:///local.db")
    assert "only supports PostgreSQL" in doctor.check_database().detail


@pytest.mark.parametrize("driver_message, expected", [
    ('connection failed: FATAL: password authentication failed for user "u"', "rejected the user name or password"),
    ("could not translate host name \"ep-x.neon.tech\" to address", "host name in DATABASE_URL does not exist"),
    ("connection timeout expired", "did not answer within 15 seconds"),
    ("connection refused", "Nothing is listening"),
])
def test_preflight_turns_driver_errors_into_plain_reasons(driver_message, expected):
    what, fix = doctor._database_reason(Exception(driver_message))
    assert expected in what and fix


def test_preflight_flags_disk_storage_on_render_and_missing_bucket_settings(monkeypatch):
    with_settings(monkeypatch, storage_backend="local")
    assert doctor.check_storage().status == doctor.OK
    monkeypatch.setenv("RENDER", "true")
    wiped = doctor.check_storage()
    assert wiped.status == doctor.FAIL and "wipes" in wiped.detail and "STORAGE_BACKEND=s3" in wiped.fix
    monkeypatch.delenv("RENDER")
    settings = with_settings(monkeypatch, storage_backend="s3", s3_endpoint_url="", s3_bucket="", s3_access_key_id="",
                             s3_secret_access_key="")
    monkeypatch.setattr("app.storage.get_settings", lambda: settings)
    missing = doctor.check_storage()
    assert missing.status == doctor.FAIL and "S3_BUCKET" in missing.detail


def test_preflight_budget_and_timezone(monkeypatch):
    with_settings(monkeypatch, gemini_daily_cap=18, max_images_per_submission=8, app_timezone="Europe/London")
    assert doctor.check_budget().status == doctor.OK
    assert doctor.check_timezone().status == doctor.OK
    with_settings(monkeypatch, gemini_daily_cap=10, max_images_per_submission=8, app_timezone="Mars/Olympus")
    assert doctor.check_budget().status == doctor.WARN
    zone = doctor.check_timezone()
    assert zone.status == doctor.WARN and "UTC is used" in zone.detail


def test_preflight_gemini_presence(monkeypatch):
    assert doctor.check_gemini(client=GeminiClient("", "m")).status == doctor.FAIL
    assert "GEMINI_MODEL" in doctor.check_gemini(contact=False, client=GeminiClient("k", "")).detail
    assert doctor.check_gemini(contact=False, client=GeminiClient("k", "m")).status == doctor.OK


def test_built_in_test_image_passes_the_quality_gate():
    buffer = io.BytesIO()
    doctor.selftest_image().save(buffer, format="PNG")
    assert quality.check_image(buffer.getvalue()).warnings == []


class FakeModel:
    def __init__(self, reading=None, error=None):
        self.reading, self.error = reading, error

    def extract(self, image_bytes, mime_type, instruction, schema, patient=True):
        assert patient is False  # the test runs inside a page request
        if self.error:
            raise self.error
        return self.reading


def correct_reading() -> dict:
    rows = []
    for values in doctor.SELFTEST_ROWS:
        rows.append(dict(zip(["symbol", "side", "order_type", "qty", "fill_price", "commission", "status",
                              "closing_time", "order_id"], values)))
    return {"screen_type": "order_history", "rows": rows}


def test_model_read_test_reports_success_a_misread_and_an_api_error():
    assert doctor.model_test(FakeModel(correct_reading())).status == doctor.OK
    misread = correct_reading()
    misread["rows"][1]["fill_price"] = "341.80"
    result = doctor.model_test(FakeModel(misread))
    assert result.status == doctor.WARN and "row 2 fill_price" in result.detail and "341.20" in result.detail
    failed = doctor.model_test(FakeModel(error=GeminiError("bad_response", "Gemini rejected the request (HTTP 400). Unknown field responseSchema")))
    assert failed.status == doctor.FAIL and "responseSchema" in failed.detail


def test_the_read_test_runs_through_groq_with_groqs_own_advice():
    passed = doctor.model_test(FakeModel(correct_reading()), "Groq read test", "groq")
    assert passed.status == doctor.OK and passed.name == "Groq read test"
    missing = doctor.model_test(FakeModel(error=GeminiError("model_not_found", "no such model")), "Groq read test", "groq")
    assert missing.status == doctor.FAIL and "GROQ_MODEL" in missing.fix and "GEMINI" not in missing.fix
    odd = doctor.model_test(FakeModel(error=GeminiError("bad_response", "response_format is not supported")), "Groq read test", "groq")
    assert "another vision model" in odd.fix


# -- Seeding ----------------------------------------------------------------------

def test_blank_seed_values_count_as_not_given(monkeypatch):
    import argparse

    args = argparse.Namespace(player1=None, player2=None, equity=None, battle=None, season=None)
    monkeypatch.setenv("SEED_PLAYER_2", "   ")  # left empty in the host's dashboard
    monkeypatch.setenv("SEED_PLAYER_1", "Dave")
    assert seed.given(args, "player2") is None
    assert seed.given(args, "player1") == "Dave"
    args.player1 = "David"
    assert seed.given(args, "player1") == "David"  # the command line wins over the environment
