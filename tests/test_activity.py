"""The activity log: who signed in or changed what, from where, and never a secret."""
from __future__ import annotations

import logging
import warnings
from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace

with warnings.catch_warnings():  # starlette's notice about its httpx-based client; not ours to fix
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from app import activity, auth, main

LOGGER = "tradebattle.activity"


def logged(caplog) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == LOGGER]


def test_text_is_quoted_so_a_name_cannot_forge_a_second_line(caplog):
    with caplog.at_level(logging.INFO, logger=LOGGER):
        activity.record("admin-rename", None, by="David", player=2, old="Sam", name='Sam"\nsign-in player=1')
    [line] = logged(caplog)
    assert "\n" not in line
    assert line == 'admin-rename by="David" player=2 old="Sam" name="Sam\\"\\nsign-in player=1"'


def test_sign_ins_are_logged_with_who_and_where_but_never_the_passcode(monkeypatch, caplog):
    @contextmanager
    def no_database():
        yield SimpleNamespace()

    sam = SimpleNamespace(id=2, name="Sam")
    monkeypatch.setattr(main, "new_session", no_database)
    monkeypatch.setitem(main._starting_look, "look", {})  # what the sign-in page would read from the database
    monkeypatch.setattr(main.services, "today", lambda: date(2026, 12, 14))
    monkeypatch.setattr(main.auth, "find_player", lambda db, code, monday: sam if code == "amber otter 42" else None)
    monkeypatch.setattr(main.auth, "sign_in", lambda db, player, device="": "token-never-logged")
    monkeypatch.setattr(main.auth, "throttle", auth.Throttle(limit=1, window=60))
    client = TestClient(main.app)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        wrong = client.post("/login", data={"passcode": "plain guess 1"}, follow_redirects=False)
        blocked = client.post("/login", data={"passcode": "amber otter 42"}, follow_redirects=False)
        monkeypatch.setattr(main.auth, "throttle", auth.Throttle(limit=1, window=60))
        right = client.post("/login", data={"passcode": "amber otter 42"}, follow_redirects=False)

    assert (wrong.status_code, blocked.status_code, right.status_code) == (400, 429, 303)
    lines = logged(caplog)
    assert lines == [
        'sign-in-refused reason="wrong passcode" from="testclient"',
        'sign-in-refused reason="too many wrong passcodes" from="testclient"',
        'sign-in player=2 name="Sam" from="testclient"',
    ]
    everything = "\n".join(lines)
    assert "otter" not in everything and "guess" not in everything and "token" not in everything


def test_every_admin_action_and_key_change_writes_a_line():
    """Read from the source: each route that changes who can sign in, or what the
    battle holds, records what it did."""
    source = (main.Path(main.__file__)).read_text(encoding="utf-8")
    for event in ("sign-in", "sign-in-refused", "sign-out", "key-saved", "key-removed",
                  "admin-add-player", "admin-rename", "admin-new-passcode", "admin-remove-player",
                  "admin-view-only", "admin-stop-viewing", "admin-delete-player",
                  "admin-backup", "admin-reset-season"):
        assert f'activity.record("{event}"' in source, event
