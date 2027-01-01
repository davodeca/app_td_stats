"""The wrong-passcode limit counts by an address the visitor cannot write.

On Render a request passes Cloudflare, then Render's proxy. Render appends to the
visitor's own X-Forwarded-For, so its first entry is the visitor's choice; the limit
must not count by it, or a guesser rotates made-up addresses and is never stopped.
"""
from __future__ import annotations

import logging
import warnings
from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace

with warnings.catch_warnings():  # starlette's notice about its httpx-based client; not ours to fix
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app import auth, main

CLOUDFLARE_EDGE = "104.22.17.40"
VISITOR = "203.0.113.7"


def request(headers: dict, host: str = "10.0.0.5"):
    return SimpleNamespace(headers={k.lower(): v for k, v in headers.items()},
                           client=SimpleNamespace(host=host))


def test_cloudflare_header_wins_over_anything_the_visitor_wrote():
    assert auth.client_address(request({
        "CF-Connecting-IP": VISITOR,
        "X-Forwarded-For": f"198.51.100.1, {VISITOR}, {CLOUDFLARE_EDGE}",
    })) == VISITOR


def test_without_cloudflare_the_last_forwarded_entry_counts():
    assert auth.client_address(request({"X-Forwarded-For": f"198.51.100.1,  {VISITOR} "})) == VISITOR


def test_without_proxy_headers_the_connection_counts():
    assert auth.client_address(request({})) == "10.0.0.5"
    assert auth.client_address(request({"X-Forwarded-For": " , "})) == "10.0.0.5"
    assert auth.client_address(SimpleNamespace(headers={}, client=None)) == "unknown"


def test_a_long_header_cannot_make_a_long_key():
    assert len(auth.client_address(request({"CF-Connecting-IP": "9" * 5000}))) == 64


def test_the_throttle_forgets_visitors_with_no_recent_failures():
    throttle = auth.Throttle(limit=3, window=60)
    for n in range(50):
        assert throttle.blocked_for(f"visitor-{n}", now=0) == 0
    throttle.failed("guesser", now=0)
    assert throttle.blocked_for("guesser", now=1) == 0
    assert set(throttle._failures) == {"guesser"}
    assert throttle.blocked_for("guesser", now=120) == 0  # its failure aged out
    assert throttle._failures == {}


@contextmanager
def no_database():
    yield SimpleNamespace()


def guesser_client(monkeypatch):
    monkeypatch.setattr(main, "new_session", no_database)
    monkeypatch.setattr(main.services, "today", lambda: date(2026, 12, 14))
    monkeypatch.setitem(main._starting_look, "look", {})  # no database to ask for the admin's choice
    monkeypatch.setattr(main.auth, "find_player", lambda db, code, monday: None)
    monkeypatch.setattr(main.auth, "throttle", auth.Throttle(limit=3, window=60))
    # Wrapped the way production runs it: uvicorn --proxy-headers --forwarded-allow-ips="*"
    return TestClient(ProxyHeadersMiddleware(main.app, trusted_hosts="*"))


def test_rotating_made_up_addresses_behind_cloudflare_still_gets_locked_out(monkeypatch, caplog):
    client = guesser_client(monkeypatch)
    codes = []
    with caplog.at_level(logging.INFO, logger="tradebattle.activity"):
        for n in range(1, 5):
            response = client.post("/login", data={"passcode": f"guess number {n}"}, headers={
                "X-Forwarded-For": f"198.51.100.{n}, {VISITOR}, {CLOUDFLARE_EDGE}",
                "CF-Connecting-IP": VISITOR,
            }, follow_redirects=False)
            codes.append(response.status_code)
    assert codes == [400, 400, 400, 429]
    lines = [r.getMessage() for r in caplog.records if r.name == "tradebattle.activity"]
    assert all(line.endswith(f'from="{VISITOR}"') for line in lines), lines


def test_rotating_made_up_addresses_without_cloudflare_still_gets_locked_out(monkeypatch):
    client = guesser_client(monkeypatch)
    codes = [
        client.post("/login", data={"passcode": f"guess number {n}"},
                    headers={"X-Forwarded-For": f"198.51.100.{n}, {VISITOR}"},
                    follow_redirects=False).status_code
        for n in range(1, 5)
    ]
    assert codes == [400, 400, 400, 429]
