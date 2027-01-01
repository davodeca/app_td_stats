"""Admin, the admin's own page (app/control_room.py), and what each of its decisions does to the
players: the app closed, parts for one player, one look for all, limits on uploads, what a win
takes, a winner by the admin's word, points, the readers, the alerts, the admin's three modes, undo
and the table of trades. The battle and its clock are the ones of tests/test_voting.py.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import replace
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import main  # first: the pages come in at its end
from app import control, control_room, options, push, services
from app.config import get_settings
from app.control import ControlError
from app.models import AdminLog, Participant, Player, Trade
from tests.conftest import WEEK_START
from tests.test_control import IN_WEEK_2, LOOKS, no_vote, set_app  # noqa: F401
from tests.test_voting import ANN, EVE, NEXT, SAM, ZONE, by_name, cast, clock, db, fill, gold_and_nasdaq, made, save_week, site, vote  # noqa: F401

D = Decimal
CONTROLS = ("open", "message", "parts", "look", "names", "uploads", "limits", "late", "corrections", "first", "needs", "rank",
            "readers", "breakdown", "alerts", "download", "clear")


def season(db):
    return services.load_season(db, services.load_context(db))


def settings(**values):
    return replace(get_settings(), gemini_api_key="g" * 30, groq_api_key="q" * 30, groq_model="vision", **values)


def put(client, what: str, **fields):
    """Save one control and return the page it comes back to."""
    answer = client.post("/admin/set", data={"what": what, **fields})
    assert answer.status_code == 303 and answer.headers["location"] == f"/admin?open={what}#{what}"
    return client.get(f"/admin?open={what}").text


@pytest.fixture
def real(made, clock, monkeypatch):
    """The pages with the real main.current_viewer: it finds the app closed, a part turned off, and the
    admin in Player mode. Only the lookup of the sign-in itself is a stand-in."""
    who = {"is": ANN}

    def get_db():
        with made() as db:
            yield db

    monkeypatch.setattr(main, "new_session", made)
    monkeypatch.setattr(main.auth, "viewer_for", lambda db, token, week_start, now=None: (who["is"], False))
    main.app.dependency_overrides[main.get_db] = get_db
    try:
        yield TestClient(main.app, follow_redirects=False, cookies={"tb_session": "x"}), who
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

def test_every_control_is_on_one_page_and_opens_where_it_was_used(site, clock):
    client, who = site
    who["is"] = ANN
    page = client.get("/admin").text
    for key in CONTROLS:
        assert f'<details class="ctl" id="{key}">' in page, key
    assert page.count('class="ctl"') == len(CONTROLS) and 'href="/admin" aria-current="page"' in page
    page = put(client, "late", late_days="3")
    assert '<details class="ctl" id="late" open>' in page and 'id="g-sending" data-find-in open>' in page and page.count(" open>") == 2  # the control and its group
    assert "Saved. It applies" in page.split('id="late" open')[1].split("</details>")[0]  # said inside the control, not on top
    assert "Three days" in page and "Saved" not in client.get("/admin").text
    assert "Nothing changed." in put(client, "late", late_days="3")
    who["is"] = SAM
    assert client.get("/admin").status_code == 403 and 'href="/admin"' not in client.get("/").text


def test_a_form_changes_its_own_options_and_no_others(site, made, clock):
    client, who = site
    who["is"] = ANN
    put(client, "parts", on=["reviews", "desk"])
    put(client, "readers", on=["gemini"], readings_gemini="12", readings_groq="")
    put(client, "look", style="larp", theme="", accent="teal")
    put(client, "alerts", on=["results"], alerts_from="9", alerts_to="20", closing_hours="3")
    put(client, "limits", pictures_max="4")
    with made() as db:
        now = control.rules(db).app
        assert now["off"] == ["challenge", "pictures", "feedback"] and now["readings"] == {"gemini": 12}
        assert now["look"] == {"style": "larp", "accent": "teal"} and not now["look_all"]
        assert now["alerts_off"] == ["closing", "overtaken", "submitted", "market"] and now["closing_hours"] == 3
        assert (now["alerts_from"], now["alerts_to"], now["pictures_max"], now["recordings"]) == (9, 20, 4, False)
        assert now["uploads"] == "open" and now["late_days"] == 7
    for what, fields, says in [("late", {"late_days": "x"}, "whole number"), ("limits", {"pictures_max": "40"}, "pictures"),
                               ("alerts", {"alerts_from": "9", "alerts_to": "8", "closing_hours": "6"}, "first hour"),
                               ("late", {"late_days": "5"}, "not on the list"), ("rank", {}, "not on the list"),
                               ("needs", {"trades": "900", "days": "1", "missing": "rest"}, "up to"),
                               ("needs", {"trades": "1", "days": "1", "missing": "all"}, "up to")]:
        page = put(client, what, **fields)
        assert 'class="notice notice-error' in page and says in page, what
    assert client.post("/admin/set", data={"what": "passcode"}).headers["location"] == "/admin"
    assert "does not exist" in client.get("/admin").text


def test_old_addresses_lead_to_control(site, clock):
    client, who = site
    who["is"] = ANN
    for path in ("/control", "/control/set", "/control/trades.csv", "/admin/app", "/admin/app/options", "/admin/set", "/admin/mode"):
        assert client.get(path).headers["location"] == "/admin", path


# ---------------------------------------------------------------------------
# The app closed, and its parts for one player
# ---------------------------------------------------------------------------

def test_a_closed_app_lets_only_the_admin_in(real, clock):
    client, who = real
    who["is"] = ANN
    put(client, "open", state="closed", closed_note="Back on <b>Monday</b>.")
    assert client.get("/").status_code == 200
    who["is"] = SAM
    for path in ("/", "/submit", "/settings", "/history"):
        shut = client.get(path)
        assert shut.status_code == 503 and "Back on &lt;b&gt;Monday&lt;/b&gt;." in shut.text, path
    assert client.post("/days/no-trades", data={}).status_code == 503
    who["is"] = ANN
    put(client, "open", state="open", closed_note="")
    who["is"] = SAM
    assert client.get("/").status_code == 200


def test_one_player_can_be_without_a_part_of_the_app(real, made, clock):
    client, who = real
    assert client.post("/admin/players/2/parts", data={"on": [p for p in control.PARTS if p != "challenge"]}).headers["location"] == "/admin/players/2"
    page = client.get("/admin/players/2").text
    assert "Saved. Sam sees it" in page and "Some parts off" in client.get("/admin/players").text
    who["is"] = SAM
    assert client.get("/challenges").status_code == 403 and 'href="/challenges"' not in client.get("/").text
    who["is"] = EVE
    assert client.get("/challenges").status_code == 200
    with made() as db:
        ann, sam = by_name(db, "Ann"), by_name(db, "Sam")
        with pytest.raises(ControlError):
            control.set_part(db, ann, ann, "desk", False)
        control.forget_player(db, sam.id)
        assert control.rules(db).people["off"] == {}


def test_a_player_without_a_vote_is_not_counted_even_after_voting(db, clock):
    options.write(db, "market", {"on": True})
    cast(db, clock, "Sam", "gold")
    book, before = vote(db)
    assert len(before.votes) == 1
    control.set_part(db, by_name(db, "Ann"), by_name(db, "Sam"), "vote", False)
    book, after = vote(db)
    sam = by_name(db, "Sam").id
    assert sam not in [p.id for p in after.voters] and len(after.votes) == 0


def test_one_look_for_everyone_leaves_the_rest_to_each(site, clock):
    client, who = site
    who["is"] = ANN
    put(client, "look", style="larp", theme="black", accent="teal", look_all="1")
    who["is"] = SAM
    client.cookies.set("tb-style", "clean")
    client.cookies.set("tb-text", "large")
    page = client.get("/appearance").text
    html = page.split("<body", 1)[0]
    assert 'data-style="larp"' in html and 'data-theme="black"' in html and 'data-text="large"' in html
    assert "The admin chose one style" in page and 'name="style"' not in page and 'name="text"' in page
    who["is"] = ANN
    assert 'data-style="clean"' in client.get("/").text.split("<body", 1)[0]  # the admin keeps their own


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------

def test_limits_on_one_upload(db, clock, site):
    client, who = site
    most = lambda: services.upload_settings(settings(max_images_per_submission=8), control.rules(db)).max_images_per_submission
    assert most() == 8
    set_app(db, pictures_max=3, recordings=False)
    assert most() == 3
    page = client.get("/submit").text
    assert "video/" not in page.split('type="file"', 1)[1].split(">", 1)[0]


# ---------------------------------------------------------------------------
# Scores
# ---------------------------------------------------------------------------

def only_looks(db):
    """Lou looks on from the start, as the Players page would have it."""
    db.scalar(select(Participant).where(Participant.player_id == by_name(db, "Lou").id)).left_on = WEEK_START
    db.commit()


def week_one(db, clock):
    """Week 1: Sam +0.5%, Ann +0.3%, Eve +0.1%. Now it is week 2."""
    only_looks(db)
    at = datetime.combine(WEEK_START, time(10))
    save_week(db, "Sam", WEEK_START, "100500", [fill("XAUUSD", "buy", "1", "2000", at), fill("XAUUSD", "sell", "1", "2501", at + timedelta(hours=1), "500")])
    save_week(db, "Ann", WEEK_START, "100300", gold_and_nasdaq(WEEK_START))
    save_week(db, "Eve", WEEK_START, "100100", gold_and_nasdaq(WEEK_START + timedelta(days=1)))
    clock.now = IN_WEEK_2


def names(db, ids):
    return [db.get(Player, i).name if i else None for i in ids]


def test_what_a_win_takes(db, clock):
    week_one(db, clock)
    assert names(db, season(db).summary.winners[:1]) == ["Sam"]
    control.set_needs(db, by_name(db, "Ann"), WEEK_START, 3, 0, "nobody", LOOKS)
    data = season(db)
    assert names(db, data.summary.winners[:1]) == ["Ann"]  # Sam has two orders, Ann four
    control.set_needs(db, by_name(db, "Ann"), WEEK_START, 0, 2, "nobody", LOOKS)
    assert season(db).summary.winners[0] is None  # nobody traded on two days
    control.set_needs(db, by_name(db, "Ann"), NEXT, 0, 0, "nobody", LOOKS)
    assert season(db).summary.winners[0] is None  # a rule from week 2 on leaves week 1 as it was


def test_a_week_someone_never_sent_can_still_be_won(db, clock):
    only_looks(db)
    save_week(db, "Ann", WEEK_START, "100300", gold_and_nasdaq(WEEK_START))
    clock.now = datetime.combine(NEXT + timedelta(days=9), time(12), tzinfo=ZONE)  # two weeks on: late days are over
    assert season(db).summary.winners[0] is None
    control.set_needs(db, by_name(db, "Ann"), WEEK_START, 0, 0, "rest", LOOKS)
    assert names(db, season(db).summary.winners[:1]) == ["Ann"]


def test_a_winner_by_the_admins_word_and_points(site, made, clock):
    client, who = site
    with made() as db:
        week_one(db, clock)
    who["is"] = ANN
    week = str(WEEK_START)
    said = lambda: client.get("/admin/weeks").text
    client.post("/admin/weeks/winner", data={"week": str(NEXT), "player": "2", "reason": "x"})
    assert "still running" in said()
    for form, says in [({"player": "4", "reason": "x"}, "Pick someone who played"), ({"player": "3", "reason": " "}, "Say why")]:
        client.post("/admin/weeks/winner", data={"week": week, **form})
        assert says in said(), form
    client.post("/admin/weeks/winner", data={"week": week, "player": "3", "reason": "Sam used the wrong account"})
    assert "Eve won week 1" in said()
    who["is"] = SAM
    page = client.get(f"/week/{week}").text
    assert "Sam used the wrong account" in page
    with made() as db:
        assert names(db, season(db).summary.winners[:1]) == ["Eve"]
    who["is"] = ANN
    client.post("/admin/weeks/winner", data={"week": week, "player": "0", "reason": "Called off"})
    with made() as db:
        assert season(db).summary.winners[0] is None
    client.post("/admin/weeks/winner", data={"week": week, "player": ""})
    for points, reason, says in [("abc", "x", "like 1.5"), ("0", "x", "like 1.5"), ("101", "x", "up to 100"), ("1", "", "Say why"), ("", "", "no points from you")]:
        client.post("/admin/weeks/points", data={"week": week, "player": "1", "points": points, "reason": reason})
        assert says in said(), points
    client.post("/admin/weeks/points", data={"week": week, "player": "1", "points": "0,5", "reason": "Won the quiz"})
    assert "Ann has +0.50 points from you in week 1." in said()
    with made() as db:
        data = season(db)
        assert names(db, data.summary.winners[:1]) == ["Ann"]  # 0.3 + 0.5 over 0.5
    who["is"] = SAM
    assert "Won the quiz" in client.get(f"/week/{week}").text
    who["is"] = ANN
    client.post("/admin/weeks/points", data={"week": week, "player": "1", "points": ""})
    with made() as db:
        assert names(db, season(db).summary.winners[:1]) == ["Sam"] and control.rules(db).weeks["points"] == {}


def test_the_season_table_by_weeks_won(db, clock):
    week_one(db, clock)
    save_week(db, "Ann", NEXT, "110000", gold_and_nasdaq(NEXT))
    order = lambda: [row["player"].name for row in main.standings({"ctx": services.load_context(db), "data": season(db)})]
    by_return = order()
    assert by_return[0] == "Ann"
    set_app(db, rank="wins")
    assert order()[0] == "Sam"  # one week won, though Ann's return is ahead


# ---------------------------------------------------------------------------
# Readers and alerts
# ---------------------------------------------------------------------------

def test_a_reader_that_is_off_reads_nothing_on_the_shared_key(db):
    assert services.daily_cap(db, "gemini", settings()) > 0
    set_app(db, readers_off=["gemini"])
    assert services.daily_cap(db, "gemini", settings()) == 0 and services.daily_cap(db, "groq", settings()) > 0
    assert [name for name, *_ in services.shared_budget(db, settings(), ["gemini", "groq"])] == ["Groq"]


def test_alerts_that_are_off_reach_nobody_but_a_word_from_the_admin_does(db, clock):
    sam = by_name(db, "Sam")
    push.subscribe(db, sam.id, "https://fcm.googleapis.com/fcm/send/a", "p" * 87, "a" * 22)
    reached = lambda kind: len(push.deliveries(db, [sam], push.Alert(kind, "t", "b", "/", "tag")))
    assert [reached(kind) for kind in ("results", "closing", "message")] == [1, 1, 1]
    set_app(db, alerts_off=["results"])
    assert [reached(kind) for kind in ("results", "closing", "message")] == [0, 1, 1]
    set_app(db, closed=True)
    assert [reached(kind) for kind in ("results", "closing", "message")] == [0, 0, 1]


# ---------------------------------------------------------------------------
# The admin's three modes, and the tab that can be hidden
# ---------------------------------------------------------------------------

def mode(client, which: str, back: str = "/admin") -> str:
    answer = client.post("/admin/mode", data={"mode": which, "back": back})
    assert answer.status_code == 303, which
    return answer.headers["location"]


def test_in_player_mode_the_admin_is_a_player_everywhere(real, clock):
    client, who = real
    assert mode(client, "player") == "/settings#mode"  # a player has no Admin page to come back to
    home, you = client.get("/").text, client.get("/settings").text
    assert 'href="/admin"' not in home + you and 'href="/submit"' in home
    assert 'action="/admin/mode"' in you and "Player mode is on." in you
    assert client.get("/admin").status_code == 403 and client.get("/admin/players").status_code == 403
    assert client.post("/admin/set", data={"what": "late", "late_days": "3"}).status_code == 403
    assert client.post("/alerts", data={}).status_code != 403  # but what a player can do, works
    assert mode(client, "admin", "/settings") == "/settings#mode"
    assert client.get("/admin").status_code == 200 and 'href="/admin"' in client.get("/").text


def test_modes_are_only_for_the_admin(real, clock):
    client, who = real
    who["is"] = SAM
    assert client.post("/admin/mode", data={"mode": "admin"}).status_code == 403
    assert client.post("/admin/tab", data={"show": "0"}).status_code == 403
    assert 'action="/admin/mode"' not in client.get("/settings").text
    who["is"] = ANN
    mode(client, "player")
    who["is"] = SAM  # the admin's choice says nothing about anyone else
    assert client.post("/admin/mode", data={"mode": "admin"}).status_code == 403 and client.get("/admin").status_code == 403


def test_the_admin_finds_the_way_back_from_a_closed_app(real, clock):
    client, who = real
    client.post("/admin/set", data={"what": "open", "state": "closed", "closed_note": "Soon"})
    mode(client, "player")
    shut = client.get("/")
    assert shut.status_code == 503 and "Soon" in shut.text and "Back to admin" in shut.text
    who["is"] = SAM
    assert "Back to admin" not in client.get("/").text
    who["is"] = ANN
    mode(client, "admin")
    assert client.get("/admin").status_code == 200


def test_a_spectator_admin_is_off_the_scoreboard_and_keeps_every_control(real, made, clock):
    client, who = real
    with made() as db:
        save_week(db, "Ann", WEEK_START, "101000", gold_and_nasdaq(WEEK_START))
    assert mode(client, "spectator") == "/admin"
    page = client.get("/admin").text
    assert "Spectator mode is on." in page and 'value="spectator" aria-pressed="true"' in page
    assert 'href="/submit"' not in client.get("/").text
    with made() as db:
        ctx = services.load_context(db)
        ann = by_name(db, "Ann").id
        assert not ctx.plays(ann, ctx.current)
        assert ann not in season(db).summary.players or season(db).summary.players[ann].weeks_won == 0
        _, v = vote(db)
        assert ann not in [p.id for p in v.voters]
        assert len(db.scalars(select(Trade)).all()) == 4  # nothing of theirs is gone
    assert client.post("/admin/set", data={"what": "late", "late_days": "3"}).status_code == 303
    mode(client, "admin")
    with made() as db:
        ctx = services.load_context(db)
        assert ctx.plays(by_name(db, "Ann").id, ctx.current)  # back in the same week: as if never away
        assert control.rules(db).people["out"] == {}


def test_the_admin_tab_hides_and_the_page_stays_under_you(real, clock):
    client, who = real
    assert client.post("/admin/tab", data={"show": "0", "back": "/admin"}).headers["location"] == "/admin"
    home, page, you = (client.get(path).text for path in ("/", "/admin", "/settings"))
    assert 'href="/admin"' not in home
    assert 'class="back-link" href="/settings"' in page and "Show the Admin tab" in page and 'href="/settings" aria-current="page"' in page
    assert 'href="/admin"' in you
    client.post("/admin/tab", data={"show": "1", "back": "/settings"})
    assert 'href="/admin"' in client.get("/").text


def test_a_player_who_sits_out_keeps_their_pages_and_their_orders(real, made, clock):
    client, who = real
    with made() as db:
        save_week(db, "Sam", WEEK_START, "101000", gold_and_nasdaq(WEEK_START))
    assert client.post("/admin/players/2/rest", data={"rest": "1"}).headers["location"] == "/admin/players/2"
    page = client.get("/admin/players/2").text
    assert "Sam sits out from week 1" in page and "Let them play again" in page and "Sits out" in client.get("/admin/players").text
    with made() as db:
        ctx = services.load_context(db)
        assert not ctx.plays(by_name(db, "Sam").id, ctx.current) and len(db.scalars(select(Trade)).all()) == 4
    assert "sits out already" in (client.post("/admin/players/2/rest", data={"rest": "1"}), client.get("/admin/players/2").text)[1]
    who["is"] = SAM
    assert client.get("/").status_code == 200 and client.get("/settings").status_code == 200
    who["is"] = ANN
    client.post("/admin/players/2/rest", data={"rest": "0"})
    with made() as db:
        ctx = services.load_context(db)
        assert ctx.plays(by_name(db, "Sam").id, ctx.current)
    client.post("/admin/players/1/rest", data={"rest": "1"})
    assert "pick Spectator" in client.get("/admin/players/1").text


# ---------------------------------------------------------------------------
# The film, the vote and the week on top of the page
# ---------------------------------------------------------------------------

def test_the_film_starts_stops_and_waits_from_the_admin_page(real, made, clock):
    client, who = real
    with made() as db:
        main.film_pages.films.install(db, services.now())
        main.film_pages.films.bring(db, services.now())  # what the first start of 2.0 does (app/launch.py)
        db.commit()
    page = client.get("/admin").text
    film = re.search(r'action="/admin/intro/(\d+)/publish"', page)[1]
    assert "TradeBattle 2.0" in page and "Nobody is shown it until you start it." in page and "Start it now" in page
    later = client.post(f"/admin/intro/{film}/publish", data={"from": "admin", "who": "all", "day": str(NEXT), "at": "18:00"})
    assert later.headers["location"] == "/admin" and "Starts " in client.get("/admin").text
    who["is"] = SAM
    assert "data-stage" not in client.get("/").text
    who["is"] = ANN
    assert client.post(f"/admin/intro/{film}/publish", data={"from": "admin", "who": "all"}).headers["location"] == "/admin"
    page = client.get("/admin").text
    assert "TradeBattle 2.0 is up." in page and "0 of 3 watched it." in page and "Show it again" in page  # everyone but the admin
    assert "data-stage" not in client.get("/").text  # never the admin
    who["is"] = SAM
    assert "data-stage" in client.get("/").text
    who["is"] = ANN
    assert client.post(f"/admin/intro/{film}/stop", data={"from": "admin"}).headers["location"] == "/admin"
    refused = client.post(f"/admin/intro/{film}/files/video", data={"from": "admin"}, files={"video": ("a.mp4", b"not a video", "video/mp4")})
    assert refused.headers["location"] == "/admin" and "notice-error" in client.get("/admin").text
    who["is"] = SAM
    assert "data-stage" not in client.get("/").text


def test_week_one_is_the_admins_to_pick_and_to_take_back(real, made, clock):
    client, who = real
    clock.now = datetime.combine(NEXT + timedelta(days=1), time(12), tzinfo=ZONE)
    client.get("/")
    answer = client.post("/admin/first", data={"week": str(NEXT)})
    assert answer.headers["location"] == "/admin?open=first#first"
    page = client.get("/admin?open=first").text
    assert "1 earlier week put away" in page and "Week 1" in page and "/admin/trades.csv?weeks=all" in page
    with made() as db:
        ctx = services.load_context(db)
        assert len(ctx.weeks) == 1 and len(ctx.every) == 2 and ctx.number(ctx.current) == 1
    client.post("/admin/first", data={"week": "2020-01-06"})
    assert "Pick a week from the list." in client.get("/admin?open=first").text
    client.post("/admin/first", data={"week": "all"})
    with made() as db:
        assert len(services.load_context(db).weeks) == 2


# ---------------------------------------------------------------------------
# The record: undo
# ---------------------------------------------------------------------------

def test_a_change_can_be_put_back_until_it_moved_on(site, made, clock):
    client, who = site
    who["is"] = ANN
    put(client, "late", late_days="3")
    put(client, "uploads", uploads="paused", uploads_note="Lunch")
    page = client.get("/admin/record").text
    assert page.count('action="/admin/record/undo"') == 2
    with made() as db:
        late, paused = [line.id for line in db.scalars(select(AdminLog).order_by(AdminLog.id))]
    client.post("/admin/record/undo", data={"line": paused})
    assert "Undone: " in client.get("/admin/record").text
    with made() as db:
        now = control.rules(db).app
        assert (now["uploads"], now["uploads_note"], now["late_days"]) == ("open", "", 3)
    client.post("/admin/record/undo", data={"line": paused})
    assert "changed again since" in client.get("/admin/record").text
    put(client, "late", late_days="1")
    client.post("/admin/record/undo", data={"line": late})
    assert "changed again since" in client.get("/admin/record").text
    client.post("/admin/names", data={"battle": "The Pit", "season": "Winter"})
    with made() as db:
        names_line = db.scalars(select(AdminLog).order_by(AdminLog.id.desc())).first().id
    client.post("/admin/record/undo", data={"line": names_line})
    assert "cannot be undone" in client.get("/admin/record").text
    client.post("/admin/record/undo", data={"line": 999})
    assert "cannot be undone" in client.get("/admin/record").text


# ---------------------------------------------------------------------------
# Every trade as a table
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value, shown", [("=HYPERLINK(1)", "'=HYPERLINK(1)"), ("+1", "'+1"), ("-1", "'-1"), ("@x", "'@x"), ("\tx", "'\tx"),
                                          ("XAUUSD", "XAUUSD"), (None, ""), (D("-12.50"), "-12.5"), (D("1000"), "1000"), (3, "3"),
                                          (datetime(2026, 11, 9, 10, 5), "2026-11-09 10:05:00")])
def test_a_cell_never_runs_as_a_formula(value, shown):
    assert control_room.cell(value) == shown


def test_the_table_of_trades_has_every_order_once(site, made, clock):
    client, who = site
    with made() as db:
        week_one(db, clock)
        trade = db.scalars(select(Trade)).first()
        trade.symbol = "=cmd"
        db.commit()
    who["is"] = ANN
    answer = client.get("/admin/trades.csv")
    assert answer.headers["content-type"].startswith("text/csv") and "attachment" in answer.headers["content-disposition"]
    assert answer.headers["cache-control"] == "no-store"
    rows = list(csv.reader(io.StringIO(answer.content.decode("utf-8-sig"))))
    assert rows[0] == list(control_room.COLUMNS) and len(rows) == 1 + 2 + 4 + 4
    assert {row[0] for row in rows[1:]} == {"Ann", "Sam", "Eve"} and any(row[3] == "'=cmd" for row in rows)
    assert {row[15] for row in rows[1:]} == {"yes"}


# ---------------------------------------------------------------------------
# Nonsense
# ---------------------------------------------------------------------------

NONSENSE = ["", " ", "-1", "1e400", "NaN", "Infinity", "9" * 60, "x" * 3000, "\x00", "٣", "1,5", "<script>", "2026-13-45", "../../etc"]


@pytest.mark.parametrize("bad", NONSENSE)
def test_nonsense_in_any_form_is_an_answer_and_never_a_crash(site, made, clock, bad):
    client, who = site
    with made() as db:
        week_one(db, clock)
    who["is"] = ANN
    fields = ("state", "closed_note", "uploads", "uploads_note", "pictures_max", "late_days", "corrections", "rank", "breakdown", "on",
              "readings_gemini", "alerts_from", "alerts_to", "closing_hours", "trades", "days", "missing", "style", "theme", "accent")
    for what in [*control_room.SETS, "needs", bad]:
        assert client.post("/admin/set", data={"what": what, **{field: bad for field in fields}}).status_code == 303, what
        assert client.get("/admin", params={"open": what}).status_code == 200
    with made() as db:  # whatever was taken is a value the app knows
        now = control.rules(db).app
        assert now["late_days"] == (3 if bad == "٣" else 7) and now["rank"] == "return" and now["closing_hours"] in control.CLOSING_HOURS and 0 <= now["pictures_max"] <= control.MAX_PICTURES
        assert now["look"] == {} and set(now["off"]) <= set(control.FEATURES)
    week = str(WEEK_START)
    for path, form in [("/admin/names", {"battle": bad, "season": bad}), ("/admin/notice", {"text": bad, "tone": bad, "day": bad, "at": bad}),
                       ("/admin/weeks/winner", {"week": week, "player": bad or "x", "reason": bad}),
                       ("/admin/weeks/points", {"week": week, "player": "2", "points": bad, "reason": "x"}),
                       ("/admin/players/2/parts", {"on": bad})]:
        assert client.post(path, data=form).status_code == 303, path
    for path, form in [("/admin/weeks/winner", {"week": bad, "player": "2"}), ("/admin/weeks/points", {"week": bad, "player": bad}), ("/admin/record/undo", {"line": bad})]:
        assert client.post(path, data=form).status_code in (303, 400, 404, 422), path
    assert client.get("/admin/weeks").status_code == 200 and client.get("/admin").status_code == 200


def test_every_admin_route_there_is_refuses_a_player(site, clock):
    """Walks the app's own list of routes, so a page added later cannot be forgotten."""
    client, who = site
    who["is"] = SAM
    tried = 0
    routers = (main.app, main.control_pages.router, control_room.router, main.market_pages.router, main.film_pages.router, main.picture_pages.router)
    for route in (r for router in routers for r in router.routes):
        path = getattr(route, "path", "")
        if not path.startswith(("/admin", "/control")):
            continue
        address = path
        for name, value in (("{player_id:int}", "2"), ("{player_id}", "2"), ("{film_id:int}", "1"), ("{feedback_id}", "1"), ("{entry_id}", "1"), ("{action}", "up")):
            address = address.replace(name, value)
        assert "{" not in address, path
        needed = [p for p in route.dependant.body_params if p.field_info.is_required()]  # a whole form, so that only the admin check is left to refuse it
        files = {p.alias: ("a.bin", b"x") for p in needed if "UploadFile" in str(p.field_info.annotation)}
        form = {p.alias: "1" for p in needed if p.alias not in files}
        for method in route.methods - {"HEAD"}:
            answer = client.request(method, address, **({"data": form, "files": files or None} if method == "POST" else {}))
            tried += 1
            if method == "GET" and answer.status_code == 303:  # a form's address: the page it leads to says no
                answer = client.get(answer.headers["location"].split("#")[0])
            assert answer.status_code == 403, (method, path, answer.status_code)
    assert tried > 60
