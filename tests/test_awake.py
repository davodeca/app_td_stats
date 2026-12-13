"""The keep-awake visits: when they happen, where they go, and that nothing starts off Render.
No network: the clock, the sleep and the HTTP call are all stood in for."""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from app import awake

SOFIA = ZoneInfo("Europe/Sofia")


class Stop(Exception):
    pass


def run(times: list[datetime], answers=None):
    """keep_awake for len(times) rounds; returns the addresses it visited."""
    visited, clock, naps = [], iter(times), iter(range(len(times)))

    def sleep(seconds):
        assert seconds == awake.EVERY_SECONDS
        try:
            next(naps)
        except StopIteration:
            raise Stop

    def get(url, timeout):
        visited.append(url)
        answer = (answers or {}).get(len(visited))
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(status_code=answer or 200)

    with pytest.raises(Stop):
        awake.keep_awake("https://tb.example", lambda: next(clock), sleep=sleep, get=get)
    return visited


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 14, hour, minute, tzinfo=SOFIA)


def test_quiet_from_one_to_six_at_night():
    assert awake.waking_hours(at(0, 59)) and awake.waking_hours(at(6)) and awake.waking_hours(at(23, 59))
    assert not awake.waking_hours(at(1)) and not awake.waking_hours(at(5, 59))


def test_visits_health_every_ten_minutes_by_day_only():
    times = [at(0, 40), at(0, 50), at(1, 0), at(3, 0), at(5, 50), at(6, 0), at(12, 0)]
    assert run(times) == ["https://tb.example/healthz"] * 4   # 00:40, 00:50, 06:00, 12:00
    assert awake.EVERY_SECONDS < 15 * 60                         # Render stops a server after 15 idle minutes


def test_a_failed_visit_is_logged_and_the_visits_go_on(caplog):
    times = [at(9) + timedelta(minutes=10 * i) for i in range(8)]
    errors = {i: httpx.ConnectError("down") for i in range(1, 8)}
    with caplog.at_level("WARNING", logger="tradebattle.awake"):
        assert len(run(times, answers=errors)) == 8
    warnings = [r.getMessage() for r in caplog.records]
    assert warnings == ["could not reach https://tb.example/healthz (1 in a row)",
                        "could not reach https://tb.example/healthz (6 in a row)"]
    assert awake.ping("https://tb.example", get=lambda url, timeout: SimpleNamespace(status_code=503)) is False


def test_starts_only_on_render(monkeypatch):
    started = []

    class FakeThread:
        def __init__(self, target, args, name, daemon):
            started.append((target, args[0], name, daemon))

        def start(self):
            pass

    monkeypatch.setattr(awake.threading, "Thread", FakeThread)
    assert awake.start({}) is None                                             # this laptop, the tests
    assert awake.start({"RENDER_EXTERNAL_URL": "http://tb.example"}) is None    # only the public https address
    assert awake.start({"RENDER_EXTERNAL_URL": "https://tb.example", "KEEP_AWAKE": "0"}) is None
    assert started == []
    assert awake.start({"RENDER_EXTERNAL_URL": "https://tb.example/"}) is not None
    assert started == [(awake.keep_awake, "https://tb.example", "keep-awake", True)]
