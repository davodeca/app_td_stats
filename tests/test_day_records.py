"""Daily records: each upload names the trading day it covers; days without trades can be marked.

Same in-memory database and fixture readings as test_daily. The week stays the unit of
the battle; these tests pin how the week is shown day by day and that old uploads,
which have no day record, keep their meaning.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app import edits, services
from app.models import DayRecord, Player, StoredPicture, TradeChange, Week
from tests.conftest import FIXTURES, WEEK_START
from tests.test_daily import FixtureReader, confirm, db, storage  # noqa: F401  (fixtures)

MONDAY, TUESDAY, WEDNESDAY = WEEK_START, WEEK_START + timedelta(days=1), WEEK_START + timedelta(days=2)
FRIDAY_EVENING = datetime(2026, 11, 13, 20, 0, tzinfo=timezone.utc)


def ann(db) -> Player:
    return db.scalar(select(Player).where(Player.name == "Ann"))


def send(db, storage, *stems, day=None, note="", equity=None):
    week = db.scalar(select(Week))
    files = [services.Upload(f"{s}.png", (FIXTURES / f"{s}.png").read_bytes(), "image/png") for s in stems]
    submission = services.store_submission(
        db, storage, FixtureReader(), player=ann(db), week=week, end_equity=equity, notes="",
        uploads=files, day=day, day_note=note,
    )
    progress = services.read_captures(db, storage, FixtureReader(), submission.id)
    assert progress.finished, progress.error
    return submission


def days_of(db, submission, open_for_late=True, now=FRIDAY_EVENING):
    week = db.scalar(select(Week))
    return {d.day: d for d in services.player_days(db, ann(db), week, submission, open_for_late=open_for_late, now=now)}


def test_an_upload_for_a_day_gets_a_day_record_and_its_note(db, storage):
    monday = send(db, storage, "history_1", day=MONDAY, note="Slow open")
    record = db.scalar(select(DayRecord))
    assert (record.day, record.batch, record.note, record.confirmed_at) == (MONDAY, 1, "Slow open", None)
    assert days_of(db, monday)[MONDAY].state == "check"
    confirm(db, monday)
    assert record.confirmed_at is not None
    day = days_of(db, monday)[MONDAY]
    assert day.state == "submitted" and day.note == "Slow open" and day.trades == 4
    assert len(day.captures) == 1


def test_weekdays_without_anything_are_missing_while_the_week_is_open(db, storage):
    monday = send(db, storage, "history_1", day=MONDAY)
    confirm(db, monday)
    days = days_of(db, monday)
    assert days[TUESDAY].state == "missing" and days[TUESDAY].label == "Missing"
    assert days[date(2026, 11, 13)].state == "open"  # today, Friday
    assert days[date(2026, 11, 14)].state == "upcoming"
    closed = days_of(db, monday, open_for_late=False, now=datetime(2026, 11, 20, 12, tzinfo=timezone.utc))
    assert closed[TUESDAY].state == "missed"
    assert closed[date(2026, 11, 14)].state == "rest"  # a weekend day is never missing


def test_a_second_upload_for_the_same_day_marks_it_updated(db, storage):
    first = send(db, storage, "history_1", day=MONDAY)
    confirm(db, first)
    again = send(db, storage, "history_2", day=MONDAY)
    confirm(db, again)
    day = days_of(db, again)[MONDAY]
    assert day.state == "updated" and len(day.uploads) == 2


def test_pictures_for_another_day_wait_until_the_open_upload_is_settled(db, storage):
    send(db, storage, "history_1", day=MONDAY)
    with pytest.raises(services.SubmissionError, match="still waiting"):
        send(db, storage, "history_2", day=TUESDAY)
    assert len(db.scalars(select(DayRecord)).all()) == 1


def test_more_pictures_for_the_waiting_day_join_it(db, storage):
    first = send(db, storage, "history_1", day=MONDAY, note="")
    more = send(db, storage, "history_2", day=MONDAY, note="Added the rest")
    assert more.id == first.id and more.latest_batch == 1
    record = db.scalar(select(DayRecord))
    assert record.note == "Added the rest" and len(db.scalars(select(DayRecord)).all()) == 1


def test_discarding_drops_the_waiting_day_and_keeps_confirmed_ones(db, storage):
    monday = send(db, storage, "history_1", day=MONDAY)
    confirm(db, monday)
    tuesday = send(db, storage, "history_2", day=TUESDAY)
    services.discard_pending(db, storage, tuesday)
    assert [r.day for r in db.scalars(select(DayRecord))] == [MONDAY]


def test_a_day_without_trades_can_be_marked_and_cleared(db, storage):
    week = db.scalar(select(Week))
    services.mark_no_trades(db, ann(db), week, TUESDAY, "Markets closed for me")
    assert days_of(db, None)[TUESDAY].state == "no_trades"
    assert days_of(db, None)[TUESDAY].note == "Markets closed for me"
    assert services.clear_no_trades(db, ann(db), week, TUESDAY)
    assert days_of(db, None)[TUESDAY].state == "missing"


def test_a_day_with_pictures_cannot_be_marked_without_trades(db, storage):
    monday = send(db, storage, "history_1", day=MONDAY)
    confirm(db, monday)
    with pytest.raises(services.SubmissionError, match="already has pictures"):
        services.mark_no_trades(db, ann(db), db.scalar(select(Week)), MONDAY)


def test_pictures_for_a_day_marked_without_trades_replace_the_mark(db, storage):
    services.mark_no_trades(db, ann(db), db.scalar(select(Week)), MONDAY)
    monday = send(db, storage, "history_1", day=MONDAY)
    assert not db.scalars(select(DayRecord).where(DayRecord.no_trades.is_(True))).all()
    confirm(db, monday)
    assert days_of(db, monday)[MONDAY].state == "submitted"


def test_an_upload_from_before_day_records_is_read_by_its_arrival_day(db, storage):
    old = send(db, storage, "history_1")  # no day: the way every upload worked before
    confirm(db, old)
    assert db.scalar(select(DayRecord)) is None
    for capture in old.captures:
        capture.uploaded_at = datetime(2026, 11, 10, 18, 0, tzinfo=timezone.utc)
    db.commit()
    day = days_of(db, old)[TUESDAY]
    assert day.state == "submitted" and day.uploads[0].inferred
    assert services.upload_day(db, old, 1) == TUESDAY


def test_starting_the_week_over_drops_its_day_records(db, storage):
    monday = send(db, storage, "history_1", day=MONDAY)
    confirm(db, monday)
    week = db.scalar(select(Week))
    files = [services.Upload("h.png", (FIXTURES / "history_2.png").read_bytes(), "image/png")]
    services.store_submission(db, storage, FixtureReader(), player=ann(db), week=week, end_equity=None, notes="",
                              uploads=files, mode="replace", day=TUESDAY)
    assert [r.day for r in db.scalars(select(DayRecord))] == [TUESDAY]


def test_the_weekly_result_is_unchanged_by_day_records(db, storage):
    monday = send(db, storage, "history_1", day=MONDAY)
    confirm(db, monday)
    tuesday = send(db, storage, "history_2", "account_summary", day=TUESDAY)
    confirm(db, tuesday, equity="100244.00")
    ctx = services.load_context(db, on=WEEK_START)
    detail = services.week_detail(db, services.load_season(db, ctx), ctx.current)
    pw = next(p for p in detail.players if p.player.name == "Ann")
    # The same return as test_daily's two uploads without day records.
    assert pw.ret.return_pct == Decimal("0.244") and pw.days == 2


def test_the_admin_takes_one_day_out_and_the_rest_stays(db, storage):
    monday = send(db, storage, "history_1", day=MONDAY, equity=Decimal("100500"))
    confirm(db, monday)
    kept = {t.order_id for t in monday.trades}
    tuesday = send(db, storage, "history_2", day=TUESDAY, equity=Decimal("101000"))
    confirm(db, tuesday)
    db.scalar(select(DayRecord).where(DayRecord.day == MONDAY)).equity = Decimal("100500")
    both, week = {t.order_id for t in tuesday.trades}, db.scalar(select(Week))
    assert kept < both
    gone = services.clear_day(db, ann(db), week, TUESDAY, ann(db))
    db.expire_all()
    assert gone == len(both - kept) and {t.order_id for t in tuesday.trades} == kept
    assert tuesday.end_equity == Decimal("100500") and [r.day for r in db.scalars(select(DayRecord))] == [MONDAY]
    assert len(tuesday.captures) == 1 and len(db.scalars(select(StoredPicture)).all()) == 2  # the picture is in the library still
    lines = list(db.scalars(select(TradeChange)))
    assert {line.kind for line in lines} == {"removed"} and len(lines) == gone
    assert days_of(db, tuesday)[TUESDAY].state == "missing"
    edits.undo(db, lines[0], ann(db))  # an order can be put back, without its picture
    assert len(tuesday.trades) == len(kept) + 1


def test_taking_out_the_only_day_leaves_the_week_empty(db, storage):
    monday = send(db, storage, "history_1", day=MONDAY)
    week = db.scalar(select(Week))
    with pytest.raises(services.SubmissionError, match="nothing saved"):
        services.clear_day(db, ann(db), week, TUESDAY, ann(db))
    with pytest.raises(services.SubmissionError):  # it waits to be checked: saved or discarded first
        services.clear_day(db, ann(db), week, MONDAY, ann(db))
    confirm(db, monday)
    assert services.clear_day(db, ann(db), week, MONDAY, ann(db)) == 4
    assert db.scalar(select(DayRecord)) is None and days_of(db, None)[MONDAY].state == "missing"
