"""Control, the admin's own page (app/control_room.py), and what each of its decisions does to the
players: the app closed, parts for one player, one look for all, limits on uploads, what a win
takes, a winner by the admin's word, points, the readers, the alerts, looking as a player, undo
and the table of trades. The battle and its clock are the ones of tests/test_voting.py.
"""
from __future__ import annotations

import csv
import io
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
CONTROLS = ("open", "message", "parts", "look", "names", "as-player", "uploads", "limits", "late", "corrections", "needs", "rank",
            "readers", "breakdown", "alerts", "download", "clear")


def season(db):
    return services.load_season(db, services.load_context(db))


def settings(**values):
    return replace(get_settings(), gemini_api_key="g" * 30, groq_api_key="q" * 30, groq_model="vision", **values)


def put(client, what: str, **fields):
    """Save one control and return the page it comes back to."""
    answer = client.post("/control/set", data={"what": what, **fields})
    assert answer.status_code == 303 and answer.headers["location"] == f"/control?open={what}#{what}"
    return client.get(f"/control?open={what}").text


@pytest.fixture
def real(made, clock, monkeypatch):
    """The pages with the real main.current_viewer: it finds the app closed, a part turned off, and the
    cookie that looks as a player. Only the lookup of the sign-in itself is a stand-in."""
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
    page = client.get("/control").text
    for key in CONTROLS:
        assert f'<details class="ctl" id="{key}">' in page, key
    assert page.count('class="ctl"') == len(CONTROLS) and 'href="/control" aria-current="page"' in page
    page = put(client, "late", late_days="3")
    assert '<details class="ctl" id="late" open>' in page and page.count(" open>") == 1
    assert "Saved. It applies" in page.split('id="late" open')[1].split("</details>")[0]  # said inside the control, not on top
    assert "Three days" in page and "Saved" not in client.get("/control").text
    assert "Nothing changed." in put(client, "late", late_days="3")
    who["is"] = SAM
    assert client.get("/control").status_code == 403 and 'href="/control"' not in client.get("/").text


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
    assert client.post("/control/set", data={"what": "passcode"}).headers["location"] == "/control"
    assert "does not exist" in client.get("/control").text


def test_old_addresses_lead_to_control(site, clock):
    client, who = site
    who["is"] = ANN
    for path in ("/admin/app", "/admin/app/options", "/control/set", "/control/as-player"):
        assert client.get(path).headers["location"] == "/control", path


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
    assert "Saved. Sam sees it" in page and "Some parts off" in client.get("/control").text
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
# Looking as a player
# ---------------------------------------------------------------------------

def test_looking_as_a_player_shows_their_app_and_sends_nothing(real, clock):
    client, who = real
    assert client.post("/control/as-player").headers["location"] == "/"
    home = client.get("/").text
    assert "You see the app as a player." in home and 'href="/control"' not in home
    assert client.get("/control").status_code == 403 and client.get("/admin").status_code == 403
    for path, form in (("/control/set", {"what": "late", "late_days": "3"}), ("/days/no-trades", {"day": str(WEEK_START)}), ("/alerts", {})):
        assert client.post(path, data=form).status_code == 403, path
    back = client.post("/control/as-player/stop")
    assert back.headers["location"] == "/control?open=as-player#as-player"
    assert client.get("/control").status_code == 200 and "You see the app as a player." not in client.get("/").text


def test_the_cookie_that_looks_as_a_player_gives_a_player_nothing(real, clock):
    client, who = real
    who["is"] = SAM
    client.cookies.set(main.AS_PLAYER, "1")
    assert "You see the app as a player." not in client.get("/").text and client.get("/control").status_code == 403
    assert client.post("/control/as-player").status_code == 403
    assert client.post("/control/as-player/stop").headers["location"] == "/"


def test_the_admin_finds_the_way_back_from_a_closed_app(real, clock):
    client, who = real
    client.post("/control/set", data={"what": "open", "state": "closed", "closed_note": "Soon"})
    client.post("/control/as-player")
    shut = client.get("/")
    assert shut.status_code == 503 and "Soon" in shut.text and 'action="/control/as-player/stop"' in shut.text
    client.post("/control/as-player/stop")
    assert client.get("/control").status_code == 200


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
    client.post("/control/names", data={"battle": "The Pit", "season": "Winter"})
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
    answer = client.get("/control/trades.csv")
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
        assert client.post("/control/set", data={"what": what, **{field: bad for field in fields}}).status_code == 303, what
        assert client.get("/control", params={"open": what}).status_code == 200
    with made() as db:  # whatever was taken is a value the app knows
        now = control.rules(db).app
        assert now["late_days"] == (3 if bad == "٣" else 7) and now["rank"] == "return" and now["closing_hours"] in control.CLOSING_HOURS and 0 <= now["pictures_max"] <= control.MAX_PICTURES
        assert now["look"] == {} and set(now["off"]) <= set(control.FEATURES)
    week = str(WEEK_START)
    for path, form in [("/control/names", {"battle": bad, "season": bad}), ("/control/notice", {"text": bad, "tone": bad, "day": bad, "at": bad}),
                       ("/admin/weeks/winner", {"week": week, "player": bad or "x", "reason": bad}),
                       ("/admin/weeks/points", {"week": week, "player": "2", "points": bad, "reason": "x"}),
                       ("/admin/players/2/parts", {"on": bad})]:
        assert client.post(path, data=form).status_code == 303, path
    for path, form in [("/admin/weeks/winner", {"week": bad, "player": "2"}), ("/admin/weeks/points", {"week": bad, "player": bad}), ("/admin/record/undo", {"line": bad})]:
        assert client.post(path, data=form).status_code in (303, 400, 404, 422), path
    assert client.get("/admin/weeks").status_code == 200 and client.get("/control").status_code == 200


def test_every_admin_route_there_is_refuses_a_player(site, clock):
    """Walks the app's own list of routes, so a page added later cannot be forgotten."""
    client, who = site
    who["is"] = SAM
    tried = 0
    routers = (main.app, main.control_pages.router, control_room.router, main.market_pages.router, main.film_pages.router, main.picture_pages.router)
    for route in (r for router in routers for r in router.routes):
        path = getattr(route, "path", "")
        if not path.startswith(("/admin", "/control")) or path == "/control/as-player/stop":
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
