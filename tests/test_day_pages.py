"""The Submit and Days pages over a real (in-memory) database, signed in as a player.

The calendar is held on Wednesday Nov 11, 2026 (week Nov 9 - 15). No model is called:
uploads stop at the storage step, which is replaced.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import main, services
from app.auth import Viewer
from app.db import Base
from app.models import Battle, DayRecord, Participant, Player, Ruleset, Season

WEDNESDAY = date(2026, 11, 11)


def as_viewer(viewer: Viewer):
    def guard(request: Request) -> Viewer:
        request.state.viewer = viewer
        return viewer
    return guard


@pytest.fixture
def site(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Made = sessionmaker(engine, expire_on_commit=False)
    with Made() as db:
        battle, rules = Battle(name="Friends"), Ruleset(name="Rules")
        ann = Player(name="Ann", accent_color="p1", start_equity=Decimal("100000"), is_admin=True)
        sam = Player(name="Sam", accent_color="p2", start_equity=Decimal("100000"))
        db.add_all([battle, rules, ann, sam])
        db.flush()
        db.add_all([Participant(battle_id=battle.id, player_id=ann.id), Participant(battle_id=battle.id, player_id=sam.id),
                    Season(battle_id=battle.id, name="One", ruleset_id=rules.id, started_on=date(2026, 11, 2))])
        db.commit()
    monkeypatch.setattr(services, "today", lambda: WEDNESDAY)

    def get_db():
        with Made() as db:
            yield db

    main.app.dependency_overrides[main.get_db] = get_db
    viewer = {"who": Viewer(2, "Sam", False, "p2")}

    def signed_in(request: Request) -> Viewer:
        return as_viewer(viewer["who"])(request)

    main.app.dependency_overrides[main.current_viewer] = signed_in
    try:
        yield TestClient(main.app), Made, viewer
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)
        main.app.dependency_overrides.pop(main.current_viewer, None)


def test_the_submit_page_offers_the_days_and_starts_on_today(site):
    client, _, _ = site
    html = client.get("/submit").text
    assert "Submit a day" in html and "Trading day" in html
    days = re.findall(r'name="day" value="([\d-]+)"([^>]*)>', html)
    week = [d for d, _ in days]
    assert "2026-11-09" in week and "2026-11-15" in week and "2026-11-02" in week  # this week and last (late)
    checked = [d for d, attrs in days if "checked" in attrs]
    assert checked == ["2026-11-11"]
    assert all("disabled" in attrs for d, attrs in days if d > "2026-11-11")
    assert "Wednesday Nov 11" in html and "No trades this day" in html


def test_a_day_link_from_the_days_page_picks_that_day(site):
    client, _, _ = site
    html = client.get("/submit?day=2026-11-09").text
    assert re.search(r'value="2026-11-09"[^>]*checked', html)


def test_no_trades_marks_the_day_and_the_days_page_says_so(site):
    client, Made, _ = site
    sent = client.post("/days/no-trades", data={"player_id": "2", "day": "2026-11-10", "notes": "Flat day"},
                       follow_redirects=False)
    assert sent.status_code == 303 and sent.headers["location"] == "/days?week=2026-11-09&player=2&saved=2026-11-10"
    page = client.get(sent.headers["location"]).text
    assert "Tuesday Nov 10 is in as a day without trades" in page
    assert "Flat day" in page and "Undo no trades" in page
    with Made() as db:
        record = db.scalar(select(DayRecord))
        assert (record.day, record.no_trades, record.batch, record.note) == (date(2026, 11, 10), True, None, "Flat day")
    cleared = client.post("/days/no-trades/clear", data={"player_id": "2", "day": "2026-11-10"}, follow_redirects=False)
    assert cleared.status_code == 303
    with Made() as db:
        assert db.scalar(select(DayRecord)) is None


def test_a_player_cannot_mark_another_players_day_or_a_day_ahead(site):
    client, _, _ = site
    assert client.post("/days/no-trades", data={"player_id": "1", "day": "2026-11-10"}).status_code == 403
    for day, why in (("2026-11-12", "today or an earlier day"), ("2026-10-27", "week is closed"), ("nonsense", "today or an earlier day")):
        refused = client.post("/days/no-trades", data={"player_id": "2", "day": day})
        assert refused.status_code == 409 and why in refused.text, day  # the reason, not "the form was cut short"


def test_the_admin_can_mark_a_day_for_anyone(site):
    client, _, viewer = site
    viewer["who"] = Viewer(1, "Ann", True, "p1")
    assert client.post("/days/no-trades", data={"player_id": "2", "day": "2026-11-09"},
                       follow_redirects=False).status_code == 303


def test_the_days_page_shows_everyone_and_missing_weekdays(site):
    client, _, _ = site
    html = client.get("/days").text
    assert "Who has sent what" in html and "Ann" in html and "Sam" in html
    assert "Monday Nov 9: Missing" in html and "Wednesday Nov 11: Not sent yet" in html
    assert "Thursday Nov 12: Upcoming" in html
    assert "Sam</span>'s days" in html  # the viewer's own days open by default
    assert "0 of 3 days sent" in html


def test_the_days_page_steps_between_weeks_and_jumps_to_a_date(site):
    client, _, _ = site
    html = client.get("/days?on=2026-11-04").text
    assert "Week 1" in html and "open for late uploads" in html and 'rel="next"' in html
    assert client.get("/days?week=2020-01-06").status_code == 404


def test_pictures_for_a_day_ahead_are_refused_with_a_reason(site):
    client, _, _ = site
    response = client.post("/submit", data={"player_id": "2", "day": "2026-11-13"},
                           files=[("files", ("h.png", b"x", "image/png"))])
    assert response.status_code == 400 and "That day has not come yet" in response.text


def test_pictures_for_a_day_are_stored_with_that_day(site, monkeypatch, tmp_path):
    client, _, _ = site
    seen = {}

    def store(db, storage, gemini, **kwargs):
        seen.update(kwargs)
        raise services.SubmissionError("stopped here in the test")

    monkeypatch.setattr(main, "get_storage", lambda: object())
    monkeypatch.setattr(services, "store_submission", store)
    response = client.post("/submit", data={"player_id": "2", "day": "2026-11-10", "notes": " Busy open "},
                           files=[("files", ("h.png", b"x", "image/png"))])
    assert response.status_code == 400 and "stopped here in the test" in response.text
    assert seen["day"] == date(2026, 11, 10) and seen["day_note"] == "Busy open" and seen["notes"] == ""
    assert seen["week"].week_start == date(2026, 11, 9)


def test_nobody_chooses_whose_days_an_upload_goes_to(site):
    """The form is always the signed-in person's own. Only the admin can name someone else, by a link."""
    client, _, viewer = site
    own = client.get("/submit?player=1").text  # Sam names Ann: still Sam's form
    assert 'name="player_id" value="2"' in own and "<select" not in own and "Sending for" not in own
    viewer["who"] = Viewer(1, "Ann", True, "p1")
    mine = client.get("/submit").text
    assert 'name="player_id" value="1"' in mine and "<select" not in mine and "Sending for" not in mine
    theirs = client.get("/submit?player=2").text
    assert 'name="player_id" value="2"' in theirs and "Sending for" in theirs and "as the admin" in theirs


def test_the_server_refuses_pictures_for_somebody_else(site, monkeypatch):
    client, _, viewer = site
    kept = []

    def store(db, storage, gemini, **kwargs):
        kept.append(kwargs["player"].name)
        raise services.SubmissionError("stopped here in the test")

    monkeypatch.setattr(main, "get_storage", lambda: object())
    monkeypatch.setattr(services, "store_submission", store)
    files = lambda: [("files", ("h.png", b"x", "image/png"))]
    refused = client.post("/submit", data={"player_id": "1", "day": "2026-11-10"}, files=files())
    assert refused.status_code == 400 and "You can only upload your own pictures." in refused.text and kept == []
    client.post("/submit", data={"day": "2026-11-10"}, files=files())
    viewer["who"] = Viewer(1, "Ann", True, "p1")
    client.post("/submit", data={"day": "2026-11-10"}, files=files())
    client.post("/submit", data={"player_id": "2", "day": "2026-11-10"}, files=files())
    assert kept == ["Sam", "Ann", "Sam"]
    nobody = client.post("/submit", data={"player_id": "99", "day": "2026-11-10"}, files=files())
    assert nobody.status_code == 400 and "no open week" in nobody.text and len(kept) == 3


def test_the_admin_changes_days_of_a_week_that_is_closed_and_a_player_does_not(site):
    client, Made, viewer = site
    with Made() as db:
        db.scalar(select(Season)).started_on = date(2026, 10, 19)
        for person in db.scalars(select(Player)):
            person.created_at = datetime(2026, 10, 19, tzinfo=timezone.utc)
        db.commit()
    old = {"player_id": "2", "day": "2026-10-27"}
    assert client.post("/days/no-trades", data=old).status_code == 409
    assert 'action="/days/no-trades"' not in client.get("/days?week=2026-10-26&player=2").text
    viewer["who"] = Viewer(1, "Ann", True, "p1")
    assert 'action="/days/no-trades"' in client.get("/days?week=2026-10-26&player=2").text
    assert client.post("/days/no-trades", data=old).status_code == 200
    with Made() as db:
        assert db.scalar(select(DayRecord)).day == date(2026, 10, 27)
    taken = client.post("/admin/days/remove", data=old)
    assert "is taken out" in taken.text
    with Made() as db:
        assert db.scalar(select(DayRecord)) is None
    assert "nothing saved on that day" in client.post("/admin/days/remove", data=old).text
    viewer["who"] = Viewer(2, "Sam", False, "p2")
    assert client.post("/admin/days/remove", data=old).status_code == 403


def test_a_players_admin_page_lists_their_week_to_change(site):
    client, _, viewer = site
    viewer["who"] = Viewer(1, "Ann", True, "p1")
    page = client.get("/admin/players/2?week=2026-11-02").text
    assert "Week 1, to change" in page and "/days?week=2026-11-02&amp;player=2#d-2026-11-03" in page
    assert "Week 2, to change" in client.get("/admin/players/2?week=nonsense").text
