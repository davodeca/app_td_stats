"""What the admin controls from the app (app/control.py, app/control_pages.py): the rules for
everyone, the message, the weeks, one player and the record. The battle and its clock are the
ones of tests/test_voting.py: Ann runs it, Sam and Eve play, Lou only looks; it is Saturday 14
November 2026, and week 1 (from the 9th) is the current one.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app import activity, auth, control, main, options, push, scoring, services
from app.control import ControlError, Rules
from app.models import AdminLog, Capture, DayRecord, Player, PushSubscription, Setting, StoredPicture, Submission, Trade, TradeChange, WidgetKey
from tests.conftest import WEEK_START
from tests.test_voting import ANN, LOOKER, NEXT, SAM, SATURDAY, ZONE, by_name, clock, db, fill, gold_and_nasdaq, look, made, save_week, site  # noqa: F401

D = Decimal
LOOKS = {"style": ("glass", "clean", "larp"), "theme": ("dark", "light"), "accent": ("blue", "teal")}
IN_WEEK_2 = datetime.combine(NEXT + timedelta(days=1), time(12), tzinfo=ZONE)  # Tuesday of week 2
OPTIONS = {"uploads": "open", "uploads_note": "", "late_days": "7", "corrections": "open", "breakdown": "friday",
           "on": list(control.FEATURES), "alerts_from": "8", "alerts_to": "22", "style": "", "theme": "", "accent": ""}


@pytest.fixture(autouse=True)
def no_vote(made):
    """The market vote has its own tests; here it would only stand in front of the pages."""
    main._starting_look.clear()
    with made() as db:
        options.write(db, "market", {"on": False})
        db.commit()
    yield
    main._starting_look.clear()


def set_app(db, **values):
    return control.set_app(db, by_name(db, "Ann"), values, LOOKS)


# ---------------------------------------------------------------------------
# The rules by themselves
# ---------------------------------------------------------------------------

def test_without_a_change_everything_works_as_it_always_did(db):
    rules = control.rules(db)
    assert rules == Rules() and rules.upload_stop(2) == "" and all(rules.has(f) for f in control.FEATURES)
    assert db.scalar(select(func.count()).select_from(Setting).where(Setting.key != "market")) == 0  # reading writes nothing


@pytest.mark.parametrize("days, hours_after, takes", [(7, 100, True), (7, 167, True), (3, 71, True), (3, 73, False), (1, 23, True),
                                                      (1, 25, False), (0, 1, False)])
def test_how_long_a_finished_week_still_takes_days(db, clock, days, hours_after, takes):
    set_app(db, late_days=days)
    services.load_context(db)
    close = datetime.combine(NEXT, time(0), tzinfo=ZONE)
    clock.now = close + timedelta(hours=hours_after)
    ctx = services.load_context(db)
    assert [w.week_start for w in services.submittable_weeks(ctx)] == ([NEXT, WEEK_START] if takes else [NEXT])


def test_one_week_can_be_opened_again_until_its_own_time(db, clock):
    ann = by_name(db, "Ann")
    clock.now = SATURDAY + timedelta(days=21)  # week 4
    until = clock.now + timedelta(days=2)
    control.open_week(db, ann, WEEK_START, 1, until, services.now())
    weeks = [w.week_start for w in services.submittable_weeks(services.load_context(db))]
    assert len(weeks) == 3 and weeks[-1] == WEEK_START
    clock.now = until + timedelta(minutes=1)
    assert WEEK_START not in [w.week_start for w in services.submittable_weeks(services.load_context(db))]
    with pytest.raises(ControlError, match="still to come"):
        control.open_week(db, ann, WEEK_START, 1, until, services.now())
    control.shut_week(db, ann, WEEK_START, 1)
    with pytest.raises(ControlError, match="no time of its own"):
        control.shut_week(db, ann, WEEK_START, 1)


def test_the_options_are_checked_and_only_changes_are_logged(db):
    for wrong in ({"uploads": "maybe"}, {"late_days": 5}, {"corrections": "anyone"}, {"breakdown": "never"},
                  {"alerts_from": 22, "alerts_to": 8}, {"readings": {"gemini": -1}}):
        with pytest.raises(ControlError):
            set_app(db, **wrong)
    set_app(db, late_days=7)
    assert db.scalars(select(AdminLog)).all() == []
    set_app(db, late_days=3, off=["challenge", "nonsense"], look={"style": "larp", "theme": "neon"})
    line = db.scalars(select(AdminLog)).one()
    assert line.before == {"late_days": 7, "off": [], "look": {}}
    assert line.after == {"late_days": 3, "off": ["challenge"], "look": {"style": "larp"}}
    assert control.rules(db).look == {"style": "larp"}


def test_a_message_shows_until_it_is_closed_or_its_time_is_up(db, clock):
    ann = by_name(db, "Ann")
    with pytest.raises(ControlError, match="Write the message"):
        control.post_notice(db, ann, "  ", "note", None, services.now())
    control.post_notice(db, ann, "Upload by Friday, please.", "warn", clock.now + timedelta(hours=5), services.now())
    rules = control.rules(db)
    assert rules.banner(services.now())["text"] == "Upload by Friday, please." and rules.banner(services.now(), "1") is None
    assert rules.banner(services.now() + timedelta(hours=6)) is None
    control.post_notice(db, ann, "Another one.", "note", None, services.now())
    assert control.rules(db).banner(services.now(), "1")["id"] == 2  # closing the first does not close the second
    control.end_notice(db, ann)
    assert control.rules(db).banner(services.now()) is None


# ---------------------------------------------------------------------------
# A week that does not count
# ---------------------------------------------------------------------------

def test_a_void_week_moves_the_balance_on_but_scores_nothing():
    chain = scoring.equity_chain(D("100"), [D("110"), D("121"), None, D("133.1")], void=[False, True, True, False])
    assert [w.return_pct for w in chain] == [D("10"), None, None, D("10")]
    assert [w.start_equity for w in chain] == [D("100"), D("110"), D("121"), D("121")]
    season = scoring.season_summary({1: D("100"), 2: D("100")}, {1: [D("110"), D("90")], 2: [D("105"), D("130")]},
                                    closed=[True, True], void=[False, True])
    assert season.decided == [True, False] and season.winners == [1, None]
    assert season.players[1].weeks_won == 1 and season.players[2].weeks_won == 0
    assert season.players[1].cumulative_return_pct == D("10")  # the lost 20 is not in it
    assert scoring.equity_chain(D("100"), [D("110")], void=[True])[0].return_pct is None


def test_leaving_a_week_out_needs_a_reason_and_can_be_taken_back(db, clock):
    ann = by_name(db, "Ann")
    for name, equity in (("Ann", "101000"), ("Sam", "102000"), ("Eve", "99000"), ("Lou", "98000")):
        save_week(db, name, WEEK_START, equity, [])
    detail = lambda: services.week_detail(db, services.load_season(db, services.load_context(db)), services.load_context(db).weeks[0])
    assert detail().winner.name == "Sam"
    with pytest.raises(ControlError, match="Say why"):
        control.void_week(db, ann, WEEK_START, 1, " ")
    control.void_week(db, ann, WEEK_START, 1, "Everyone was away")
    assert detail().winner is None and detail().void == "Everyone was away" and not detail().decided
    assert "does not count" in services.review_blocked(db, None, detail())
    control.count_week(db, ann, WEEK_START, 1)
    assert detail().winner.name == "Sam"
    assert [line.what for line in options.history(db, "weeks")] == ["Week 1 counts again", "Week 1 does not count"]


def test_clearing_a_week_writes_the_orders_down_and_keeps_the_pictures(db, clock):
    sub = save_week(db, "Sam", WEEK_START, "100500", gold_and_nasdaq(WEEK_START))
    picture = StoredPicture(player_id=sub.player_id, sha256="a" * 64, stored_path="one.png", kind="image")
    db.add(picture)
    db.flush()
    db.add_all([Capture(submission_id=sub.id, kind="image", sha256="a" * 64, stored_path="one.png", batch=1, picture_id=picture.id),
                DayRecord(player_id=sub.player_id, week_id=sub.week_id, day=WEEK_START, batch=1)])
    db.commit()
    db.refresh(sub)
    assert services.clear_week(db, sub, by_name(db, "Ann")) == 4
    for model in (Submission, Trade, Capture, DayRecord):
        assert db.scalar(select(func.count()).select_from(model)) == 0
    kept = db.scalars(select(TradeChange)).one()
    assert kept.kind == "restarted" and len(kept.before["orders"]) == 4 and kept.before["equity"] == "100500"
    assert db.scalars(select(StoredPicture)).one().stored_path == "one.png"


# ---------------------------------------------------------------------------
# What players notice
# ---------------------------------------------------------------------------

def test_paused_uploads_stop_players_and_never_the_admin(site, made):
    client, who = site
    with made() as db:
        set_app(db, uploads="paused", uploads_note="Back on Monday")
    who["is"] = SAM
    page = client.get("/submit").text
    assert "Back on Monday" in page and 'enctype="multipart/form-data"' not in page
    sent = client.post("/submit", data={"day": "2026-11-13"}, files={"files": ("a.png", b"x", "image/png")})
    assert sent.status_code in (400, 503)
    assert client.post("/days/no-trades", data={"player_id": "2", "day": "2026-11-13"}).status_code == 403
    who["is"] = ANN
    assert 'enctype="multipart/form-data"' in client.get("/submit").text
    assert client.post("/days/no-trades", data={"player_id": "2", "day": "2026-11-13"}).status_code == 303


def test_one_paused_player_reads_why_and_the_others_go_on(site, made):
    client, who = site
    who["is"] = ANN
    assert client.post("/admin/players/2/pause", data={"reason": "Wrong account, talk to me"}).status_code == 303
    assert "Uploads paused" in client.get("/admin").text
    who["is"] = SAM
    assert "Wrong account, talk to me" in client.get("/submit").text
    assert client.post("/days/no-trades", data={"day": "2026-11-13"}).status_code == 403
    who["is"] = ANN
    client.post("/admin/players/2/resume")
    who["is"] = SAM
    assert client.post("/days/no-trades", data={"day": "2026-11-13"}).status_code == 303
    with made() as db:
        with pytest.raises(ControlError, match="Your own"):
            control.pause_player(db, by_name(db, "Ann"), by_name(db, "Ann"), "")


def test_corrections_can_be_kept_to_the_admin(site, made, clock):
    client, who = site
    with made() as db:
        order = save_week(db, "Sam", WEEK_START, "100500", gold_and_nasdaq(WEEK_START)).trades[0].id
    who["is"] = SAM
    assert "Save" in client.get(f"/orders/{order}").text
    with made() as db:
        set_app(db, corrections="admin")
    assert client.post(f"/orders/{order}/remove").status_code == 409
    who["is"] = ANN
    clock.now = SATURDAY + timedelta(days=30)  # long after the week closed
    assert client.post(f"/orders/{order}/remove").status_code == 303


def test_a_part_that_is_off_is_gone_for_players_and_stays_for_the_admin(made, clock, monkeypatch):
    """Through the real gate every page passes: a typed address is refused too."""
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "new_session", made)

    def get_db():
        with made() as db:
            yield db

    with made() as db:
        set_app(db, off=list(control.FEATURES))
    monkeypatch.setattr(auth, "viewer_for", lambda db, token, week: ({"ann": ANN, "sam": SAM}[token], False))
    main.app.dependency_overrides[main.get_db] = get_db
    try:
        sam, ann = TestClient(main.app, follow_redirects=False), TestClient(main.app, follow_redirects=False)
        sam.cookies.set(auth.COOKIE, "sam")
        ann.cookies.set(auth.COOKIE, "ann")
        for path in ("/challenges", "/challenges/firms", "/feedback", "/pictures", "/desk"):
            refused = sam.get(path)
            assert refused.status_code == 403 and "turned this part of the app off" in refused.text, path
            assert ann.get(path).status_code == 200, path
        assert sam.post(f"/week/{WEEK_START}/review").status_code == 403
        assert sam.post(f"/week/{WEEK_START}/breakdown/season/insight").status_code == 403
        home, you = sam.get("/").text, sam.get("/settings").text
        assert 'href="/challenges"' not in home and 'href="/feedback"' not in you and 'href="/pictures"' not in you
        assert 'href="/challenges"' in ann.get("/").text
        assert "Weekly review" not in sam.get(f"/week/{WEEK_START}").text
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)


def test_the_breakdown_can_open_at_any_time(site, made, clock):
    client, who = site
    clock.now = datetime.combine(WEEK_START + timedelta(days=1), time(12), tzinfo=ZONE)  # Tuesday
    page = f"/week/{WEEK_START}/breakdown"
    assert "16:00 in New York" in client.get(page).text
    with made() as db:
        set_app(db, breakdown="always")
    assert "16:00 in New York" not in client.get(page).text


def test_a_new_device_starts_with_the_admins_look_and_keeps_its_own(site, made):
    client, who = site
    assert 'data-style="glass"' in client.get("/").text
    with made() as db:
        control.set_app(db, by_name(db, "Ann"), {"look": {"style": "larp", "accent": "teal"}}, {k: main.APPEARANCE[k][1] for k in control.LOOK_KEYS})
    page = client.get("/").text
    assert 'data-style="larp"' in page and 'data-accent="teal"' in page and 'data-theme="dark"' in page
    client.cookies.set("tb-style", "clean")
    assert 'data-style="clean"' in client.get("/").text


def test_the_shared_readings_a_day_can_be_set_from_the_app(db):
    settings = main.get_settings()
    server = services.server_cap("gemini", settings)
    assert services.daily_cap(db, "gemini", settings) == server
    set_app(db, readings={"gemini": 0})
    assert services.daily_cap(db, "gemini", settings) == 0 and services.calls_remaining(db, settings) == 0
    set_app(db, readings={})
    assert services.daily_cap(db, "gemini", settings) == server


def test_alerts_keep_to_the_hours_the_admin_set(db, clock):
    ctx = services.load_context(db)
    at = lambda hour: datetime.combine(NEXT, time(hour), tzinfo=ZONE)
    assert [push.awake(ctx, at(h)) for h in (7, 8, 21, 22)] == [False, True, True, False]
    set_app(db, alerts_from=10, alerts_to=24)
    assert [push.awake(services.load_context(db), at(h)) for h in (9, 10, 23)] == [False, True, True]


# ---------------------------------------------------------------------------
# The admin's pages
# ---------------------------------------------------------------------------

POSTS = {
    "/admin/app/options": OPTIONS, "/admin/app/names": {"battle": "A", "season": "B"}, "/admin/app/notice": {"text": "Hi"},
    "/admin/app/notice/end": {}, "/admin/weeks/void": {"week": str(WEEK_START), "reason": "x"}, "/admin/weeks/count": {"week": str(WEEK_START)},
    "/admin/weeks/open": {"week": str(WEEK_START), "day": "2026-12-01"}, "/admin/weeks/shut": {"week": str(WEEK_START)},
    "/admin/weeks/remind": {"week": str(WEEK_START)}, "/admin/weeks/clear": {"week": str(WEEK_START), "player": "2", "confirm": "Sam"},
    "/admin/players/2/pause": {}, "/admin/players/2/resume": {}, "/admin/players/2/start": {"balance": "1", "reason": "x"},
    "/admin/players/2/colour": {"colour": "p4"}, "/admin/players/2/message": {"text": "Hi"}, "/admin/players/2/sign-out": {},
    "/admin/players/2/disconnect": {"what": "widget"},
}


def test_only_the_admin_gets_in(site, made):
    client, who = site
    for viewer in (SAM, LOOKER):
        who["is"] = viewer
        for page in ("/admin/app", "/admin/weeks", "/admin/record", "/admin/players/2"):
            assert client.get(page).status_code == 403, page
        for path, form in POSTS.items():
            assert client.post(path, data=form).status_code == 403, path
    with made() as db:
        assert db.scalars(select(AdminLog)).all() == [] and by_name(db, "Sam").start_equity == D("100000")
    who["is"] = ANN
    for path in POSTS:  # a typed or bookmarked address of a form goes to its page
        back = client.get(path)
        assert back.status_code == 303 and path.startswith(back.headers["location"]), path


def test_the_app_page_does_what_it_offers(site, made, clock):
    client, who = site
    who["is"] = ANN
    said = lambda: client.get("/admin/app").text
    form = {**OPTIONS, "late_days": "3", "readings_gemini": "12", "on": ["reviews", "desk"], "accent": "teal"}
    assert client.post("/admin/app/options", data=form).headers["location"] == "/admin/app"
    page = said()
    assert "Saved. It applies" in page and 'value="12"' in page
    with made() as db:
        rules = control.rules(db)
        assert rules.app["off"] == ["challenge", "pictures", "feedback"] and rules.look == {"accent": "teal"}
        assert rules.app["readings"] == {"gemini": 12}
    client.post("/admin/app/options", data={**OPTIONS, "alerts_from": "x"})
    assert "Type a whole number" in said()
    client.post("/admin/app/names", data={"battle": "The Pit", "season": "Winter"})
    assert "The Pit" in client.get("/").text
    client.post("/admin/app/names", data={"battle": "x" * 41, "season": "Winter"})
    assert "40 characters" in said()

    client.post("/admin/app/notice", data={"text": "Vote & <b>send</b>", "tone": "warn", "day": "2026-11-20", "at": "18:00"})
    who["is"] = SAM
    home = client.get("/").text
    assert "Vote &amp; &lt;b&gt;send&lt;/b&gt;" in home and "app-notice is-warn" in home
    closed = client.post("/notice/seen", data={"notice": "1", "back": "/days"})
    assert closed.headers["location"] == "/days" and "app-notice" not in client.get("/").text
    assert client.post("/notice/seen", data={"notice": "1", "back": "https://elsewhere.example"}).headers["location"] == "/"
    who["is"] = ANN
    client.cookies.clear()
    client.post("/admin/app/notice/end")
    assert "app-notice" not in client.get("/").text


def test_the_weeks_page_does_what_it_offers(site, made, clock, monkeypatch):
    client, who = site
    sent = []
    monkeypatch.setattr(push, "dispatch", lambda db, items: sent.extend(items))
    with made() as db:
        save_week(db, "Sam", WEEK_START, "100500", gold_and_nasdaq(WEEK_START))
        for name in ("Sam", "Eve"):
            db.add(PushSubscription(player_id=by_name(db, name).id, endpoint=f"https://push.example/{name}", p256dh="k", auth="a"))
        db.commit()
    who["is"] = ANN
    said = lambda: client.get("/admin/weeks").text
    page = said()
    assert "Week 1" in page and "+0.50%" in page and "Remind" in page
    client.post("/admin/weeks/remind", data={"week": str(WEEK_START), "player": "0"})
    assert [d.endpoint for d in sent] == ["https://push.example/Eve"] and "Ann and Eve: reminded on 1 device" in said()
    client.post("/admin/weeks/void", data={"week": str(WEEK_START), "reason": "Holiday"})
    assert "Left out: Holiday" in said()
    who["is"] = SAM
    home = client.get("/").text
    assert "Does not count: Holiday" in home and "Not counted" in home
    assert "Does not count" in client.get("/history").text
    assert client.get(f"/week/{WEEK_START}").status_code == 200 and client.get("/challenges").status_code == 200
    who["is"] = ANN
    client.post("/admin/weeks/count", data={"week": str(WEEK_START)})
    client.post("/admin/weeks/clear", data={"week": str(WEEK_START), "player": "2", "confirm": "nope"})
    assert "type Sam to confirm" in said()
    client.post("/admin/weeks/clear", data={"week": str(WEEK_START), "player": "2", "confirm": "sam", "reason": "Wrong account"})
    with made() as db:
        assert db.scalars(select(Submission)).all() == [] and options.history(db, "weeks", 1)[0].reason == "Wrong account"
    client.post("/admin/weeks/open", data={"week": str(WEEK_START), "day": "2026-11-30"})
    assert "open anyway" in said()
    clock.now = SATURDAY + timedelta(days=21)
    client.post("/admin/weeks/open", data={"week": str(WEEK_START), "day": "2026-12-08", "at": "18:00"})
    assert "Week 1 takes days until Tuesday 8 December, 18:00" in said()
    who["is"] = SAM
    assert client.post("/days/no-trades", data={"day": str(WEEK_START)}).status_code == 303
    assert client.post("/days/no-trades", data={"day": str(NEXT)}).status_code == 409  # week 2 stays closed
    who["is"] = ANN
    client.post("/admin/weeks/shut", data={"week": str(WEEK_START)})
    assert "general rule again" in said()
    assert client.post("/admin/weeks/void", data={"week": "2020-01-06", "reason": "x"}).status_code == 404


def test_the_player_page_does_what_it_offers(site, made, clock, monkeypatch):
    client, who = site
    sent = []
    monkeypatch.setattr(push, "dispatch", lambda db, items: sent.extend(items))
    with made() as db:
        sam = by_name(db, "Sam")
        auth.sign_in(db, sam, "Pixel 7", services.now())
        db.add_all([WidgetKey(player_id=sam.id, token_hash="w" * 64),
                    PushSubscription(player_id=sam.id, endpoint="https://push.example/Sam", p256dh="k", auth="a")])
        db.commit()
    who["is"] = ANN
    said = lambda: client.get("/admin/players/2").text
    page = said()
    assert "Pixel 7" in page and "Connected" in page and "1 device" in page
    client.post("/admin/players/2/message", data={"text": "Call me"})
    assert sent[0].alert.body == "Call me" and sent[0].alert.title == "Ann says" and "Sent to 1 device" in said()
    client.post("/admin/players/2/start", data={"balance": "50.000,00", "reason": "Smaller account"})
    client.post("/admin/players/2/start", data={"balance": "50000", "reason": ""})
    assert "Say why" in said()
    client.post("/admin/players/2/start", data={"balance": "50000", "reason": "Smaller account"})
    client.post("/admin/players/2/colour", data={"colour": "p4"})
    client.post("/admin/players/2/colour", data={"colour": "red"})
    assert "not on the list" in said()
    for what in ("widget", "alerts", "keys"):
        client.post("/admin/players/2/disconnect", data={"what": what})
    client.post("/admin/players/2/sign-out")
    page = said()
    assert "signed out on 1 device" in page and "Pixel 7" not in page and "Not set up" in page
    with made() as db:
        sam = by_name(db, "Sam")
        assert sam.start_equity == D("50000") and sam.accent_color == "p4"
        assert db.scalars(select(WidgetKey)).all() == [] and db.scalars(select(PushSubscription)).all() == []
        assert any(line.reason == "Smaller account" for line in options.history(db, "players"))
    client.post("/admin/players/1/sign-out")
    assert "sign you out here too" in client.get("/admin/players/1").text
    client.post("/admin/players/2/message", data={"text": "Hello?"})
    assert "no device of Sam takes messages" in said()
    assert client.get("/admin/players/99").status_code == 404


def test_the_record_shows_every_change_and_what_happened_lately(site, made):
    client, who = site
    who["is"] = ANN
    activity.recent.clear()
    client.post("/admin/weeks/void", data={"week": str(WEEK_START), "reason": "Holiday <i>"})
    client.post("/admin/app/names", data={"battle": "The Pit", "season": "Winter"})
    page = client.get("/admin/record").text
    assert "Week 1 does not count" in page and "Holiday &lt;i&gt;" in page and "admin week void" in page
    assert "Week 1 does not count" not in client.get("/admin/record?area=app").text.split("What happened lately")[0]
    assert client.get("/admin/record?area=nonsense").status_code == 200


def test_deleting_a_player_or_the_season_takes_its_rules_along(db, clock):
    from app import admin
    ann, sam = by_name(db, "Ann"), by_name(db, "Sam")
    control.pause_player(db, ann, sam, "x")
    control.void_week(db, ann, WEEK_START, 1, "x")
    admin.delete_player(db, services.load_context(db), sam, "Sam", None)
    assert control.rules(db).paused == {}
    admin.reset_season(db, services.load_context(db), None)
    assert control.rules(db).weeks == {"void": {}, "open": {}}
