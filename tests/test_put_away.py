"""The clean start of the second generation (app/launch.py) and the weeks it puts away (control.put_away):
they leave every page, stay in the database, and trades are still paired with them. The battle and its
clock are the ones of tests/test_voting.py; here two weeks have been played and the third is on.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app import main  # first: the page modules join it at its end
from app import admin, challenges, control, control_room, film_scripts, films, launch, options, services
from app.control import ControlError
from app.models import Capture, Challenge, DayRecord, Film, Player, Season, StoredPicture, Submission, Trade, TradeChange, Week
from tests.conftest import WEEK_START
from tests.test_voting import ANN, NEXT, SAM, ZONE, by_name, clock, db, fill, gold_and_nasdaq, look, made, save_week, site  # noqa: F401

D = Decimal
WEEK = timedelta(days=7)
THIRD = NEXT + WEEK
TUESDAY = datetime.combine(THIRD + timedelta(days=1), time(12), tzinfo=ZONE)


@pytest.fixture(autouse=True)
def played(made, clock):
    """Two finished weeks for Ann and Sam. Sam buys gold in week 2 and sells it in week 3."""
    clock.now = TUESDAY
    with made() as db:
        options.write(db, "market", {"on": False})
        for person in db.scalars(select(Player)):
            person.created_at = datetime.combine(WEEK_START, time(0), tzinfo=ZONE)
        db.commit()
        for start, ann, sam in ((WEEK_START, "101000", "99000"), (NEXT, "103000", "110000")):
            save_week(db, "Ann", start, ann, gold_and_nasdaq(start + timedelta(days=1)))
            save_week(db, "Sam", start, sam, gold_and_nasdaq(start + timedelta(days=1)))
        at = lambda day, h: datetime.combine(day, time(h))
        last = db.scalar(select(Submission).where(Submission.player_id == by_name(db, "Sam").id).order_by(Submission.week_id.desc()))
        carried = fill("XAGUSD", "buy", "10", "30", at(NEXT + timedelta(days=4), 15))
        carried.player_id, carried.week_id, carried.submission_id = last.player_id, last.week_id, last.id
        db.add(carried)
        db.commit()
        save_week(db, "Sam", THIRD, "111100", [fill("XAGUSD", "sell", "10", "31", at(THIRD, 10)), *gold_and_nasdaq(THIRD + timedelta(days=1))])


def begin(made):
    with made() as db:
        films.install(db, services.now())
        return launch.begin(db, services.now())


def rows(db) -> list[int]:
    return [db.scalar(select(func.count()).select_from(model)) for model in (Week, Submission, Trade)]


def test_the_clean_start_hides_finished_weeks_and_deletes_nothing(made, clock):
    with made() as db:
        db.scalar(select(Season)).name = "Season 1"
        db.commit()
        services.load_context(db)
        before = rows(db)
    done = begin(made)
    assert done[:2] == ["2 finished weeks kept, not shown", "Season 2 began"]
    with made() as db:
        ctx = services.load_context(db)
        assert rows(db) == before and [w.week_start for w in ctx.weeks] == [THIRD] and len(ctx.earlier) == 2
        assert ctx.number(ctx.current) == 1 and ctx.season.name == "Season 2"
        data = services.load_season(db, ctx)
        sam, ann = by_name(db, "Sam"), by_name(db, "Ann")
        assert data.summary.players[sam.id].cumulative_return_pct == D("1")  # from 110,000, not from 100,000
        assert data.summary.players[ann.id].cumulative_return_pct is None and data.summary.players[ann.id].weeks_won == 0
        detail = services.week_detail(db, data, ctx.current)
        mine = next(pw for pw in detail.players if pw.player.id == sam.id)
        silver = next(t for t in mine.trades if t.trade.symbol == "XAGUSD")
        assert detail.number == 1 and silver.pnl is not None and silver.pnl > 0  # bought in a week that is put away
        view = services.week_breakdown(db, data, ctx.current, "season")
        trips = next(pb for pb in view.players if pb.player.id == sam.id).breakdown.trips
        assert len(trips) == 3 and all(t.closed_at.date() >= THIRD for t in trips)
    assert begin(made) == []  # once


def test_a_new_install_has_nothing_to_put_away(made, clock):
    with made() as db:
        launch.mark(db)
        assert launch.begin(db, services.now()) == [] and len(services.load_context(db).weeks) == 3


def test_no_page_or_address_reaches_a_week_that_is_put_away(site, made, monkeypatch):
    client, who = site
    with made() as db:
        old = db.scalar(select(Submission).join(Week).where(Week.week_start == NEXT, Submission.player_id == 2))
        trade, day = old.trades[0], DayRecord(player_id=2, week_id=old.week_id, day=NEXT, batch=1)
        line = TradeChange(trade_id=trade.id, player_id=2, week_id=old.week_id, by_id=2, kind="edited", label="x", before={}, after={})
        picture = StoredPicture(player_id=2, sha256="a" * 64, kind="image", stored_path="p", day=NEXT, last_at=services.now(), words="",
                                facts={}, filename="old.png")
        db.add_all([day, line, picture])
        db.flush()
        capture = Capture(submission_id=old.id, stored_path="p", sha256="a" * 64, kind="image", picture_id=picture.id, uploaded_at=services.now(), batch=0)
        db.add(capture)
        db.commit()
        ids = {"submission": old.id, "trade": trade.id, "picture": picture.id, "capture": capture.id, "day": day.id, "line": line.id}
    begin(made)
    for viewer in (SAM, ANN):
        who["is"] = viewer
        for path in (f"/week/{NEXT}", f"/week/{WEEK_START}", f"/breakdown/{NEXT}", f"/orders/{ids['trade']}", f"/pictures/{ids['picture']}",
                     f"/pictures/{ids['picture']}/file", f"/capture/{ids['capture']}", f"/submit/{ids['submission']}/confirm",
                     f"/changes?week={NEXT}"):
            assert client.get(path).status_code == 404, path
        assert client.post(f"/orders/{ids['trade']}/remove").status_code == 404
        assert client.post(f"/changes/{ids['line']}/undo").status_code == 404
        assert client.post("/days/correct", data={"record": ids["day"], "equity": "1"}).status_code == 404
        for path in ("/", "/history", "/breakdown", "/days", "/pictures", "/profile/2", "/desk", "/submit", "/challenges"):
            page = client.get(path, follow_redirects=True)
            assert page.status_code == 200, path
            text = page.text
            assert str(NEXT) not in text and str(WEEK_START) not in text and "old.png" not in text and "Week 3" not in text, path
    known = client.post("/pictures/known", json={"hashes": ["a" * 64], "player": 2}).json()["known"]
    assert "earlier week" in known["a" * 64]["words"]  # still known, so nothing is counted twice
    with made() as db:
        assert db.get(Trade, ids["trade"]) is not None


def test_the_admin_brings_the_weeks_back_as_they_were(made, db):
    data = services.load_season(db, services.load_context(db))
    before = {pid: (p.cumulative_return_pct, p.weeks_won) for pid, p in data.summary.players.items()}
    begin(made)
    db.expire_all()
    ann = by_name(db, "Ann")
    with pytest.raises(ControlError, match="already"):
        control.put_away(db, ann, THIRD, 2)
    control.put_away(db, ann, NEXT, 1)
    ctx = services.load_context(db)
    assert [ctx.number(w) for w in ctx.weeks] == [1, 2]
    control.put_away(db, ann, None, 0)
    data = services.load_season(db, services.load_context(db))
    assert {pid: (p.cumulative_return_pct, p.weeks_won) for pid, p in data.summary.players.items()} == before
    assert options.history(db, "weeks")[0].what == "Every week is shown again"


def test_a_starting_balance_the_admin_types_holds_from_the_first_shown_week(made, db):
    begin(made)
    db.expire_all()
    ann, sam, ctx = by_name(db, "Ann"), by_name(db, "Sam"), services.load_context(db)
    assert ctx.start_of(sam) == D("110000") and services.start_of_week_equity(db, sam, ctx.current) == D("110000")
    control.set_start(db, ann, sam, D("100000"), "A fresh account", ctx.start_of(sam))
    ctx = services.load_context(db)
    assert ctx.start_of(sam) == D("100000") and services.start_of_week_equity(db, sam, ctx.current) == D("100000")
    assert services.load_season(db, ctx).summary.players[sam.id].cumulative_return_pct == D("11.1")
    assert sam.start_equity == D("100000") and services.start_of_week_equity(db, sam, ctx.earlier[1]) == D("99000")
    control.put_away(db, ann, None, 0)
    assert control.rules(db).weeks["starts"] == {} and services.load_context(db).start_of(sam) == D("100000")


def test_a_challenge_keeps_its_own_days_and_one_that_was_over_is_put_away(made, db):
    sam = by_name(db, "Sam")
    rules = {"rules": [], "clock": {"tz": "Europe/Sofia", "start": "00:00"}, "markets": [], "read": None, "simple": True}
    common = dict(player_id=sam.id, mode="casual", firm_id="own", program_id="own", stage_id="own", firm_name="Own", program_name="Own",
                  stage_name="One", size=D(100000), scale=D(1), rules=rules)
    needed = {c.name for c in Challenge.__table__.columns}
    over = Challenge(**{k: v for k, v in common.items() if k in needed}, started_on=WEEK_START, status="passed", finished_on=NEXT,
                     result={"verdict": "passed"})
    on = Challenge(**{k: v for k, v in common.items() if k in needed}, started_on=WEEK_START, status="running")
    db.add_all([over, on])
    db.commit()
    begin(made)
    db.expire_all()
    rec = challenges.records(db, sam)
    assert rec.since == THIRD and all(f.closing_time.date() >= THIRD for f in rec.fills) and len(rec.book.legs) == 3
    assert len(rec.whole.legs) == 7 and rec.equity == D("110000")
    assert [v.row.id for v in challenges.views(db, rec)] == [on.id]
    challenges.refresh(db, sam, rec)
    assert db.get(Challenge, over.id).result == {"verdict": "passed"}  # as it was written down


def test_the_spreadsheet_has_the_shown_weeks_or_all(made, db):
    begin(made)
    db.expire_all()
    base = main.shell(db)
    shown, every = control_room.trades_table(db, base), control_room.trades_table(db, base, every=True)
    assert shown.count("\r\n") == 1 + 5 and every.count("\r\n") == 1 + 22
    assert f",{NEXT}," in every and f",{NEXT}," not in shown


def test_deleting_everything_deletes_what_is_put_away_too(made, db):
    begin(made)
    db.expire_all()
    done = admin.reset_season(db, services.load_context(db), None)
    assert done.submissions == 5 and control.rules(db).first is None and db.scalar(select(func.count()).select_from(Trade)) == 0


@pytest.mark.parametrize("how", ["as it came", "rewritten", "own video", "deleted"])
def test_the_new_film_waits_for_the_admin_whatever_became_of_the_old_one(made, how):
    with made() as db:
        films.install(db, services.now())
        film, ann = db.scalar(select(Film).where(Film.key == "main")), by_name(db, "Ann")
        if how == "rewritten":
            film.title, film.scenes = "My words", [{**film.scenes[0], "show": "Hello."}]
        elif how == "own video":
            film.title, film.video = "My video", {"key": "v", "size": 1, "seconds": 9, "name": "a.mp4"}
        elif how == "deleted":
            films.stop(db, ann, film, services.now())
            films.remove(db, ann, film)
        db.commit()
        launch.begin(db, services.now())
        film = db.scalar(select(Film).where(Film.key == "main"))
        assert film.title == film_scripts.MAIN["title"] and film.state == "draft" and film.audience == "all" and film.video is None
        assert films.voice_state(film) == "ready" and films.due(db, by_name(db, "Sam"), services.now()) is None
        kept = [f.title for f in db.scalars(select(Film).where(Film.key.is_(None)))]
        assert kept == {"rewritten": ["My words"], "own video": ["My video"]}.get(how, [])
