"""Day-by-day uploads: each upload adds to the week, equity comes with the last one.

A real (in-memory) database and the real upload, reading and confirming code.
Only the model call is replaced: it answers with the recorded fixture readings.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app import services
from app.db import Base
from app.models import Battle, Capture, Participant, Player, Ruleset, Season, Submission, Trade, Week
from app.storage import LocalStorage
from tests.conftest import FIXTURES, WEEK_END, WEEK_START, load_pass

D = Decimal
STEMS = ("history_1", "history_2", "account_summary")


class FixtureReader:
    """Stands in for the Gemini client. run_pass is replaced below, so extract is never called."""
    provider = "gemini"
    model = "fixture-reader"
    ready = True
    on_wait = None


@pytest.fixture
def db(monkeypatch):
    by_sha = {services.sha256_hex((FIXTURES / f"{stem}.png").read_bytes()): stem for stem in STEMS}
    monkeypatch.setattr(
        services, "run_pass", lambda client, item, pass_no: load_pass(f"{by_sha[item.sha256]}.pass{pass_no}.json"),
    )
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        battle, rules = Battle(name="Friends"), Ruleset(name="Rules")
        ann = Player(name="Ann", accent_color="p1", start_equity=D("100000"))
        sam = Player(name="Sam", accent_color="p2", start_equity=D("100000"))
        session.add_all([battle, rules, ann, sam])
        session.flush()
        session.add_all([
            Participant(battle_id=battle.id, player_id=ann.id), Participant(battle_id=battle.id, player_id=sam.id),
            Season(battle_id=battle.id, name="One", ruleset_id=rules.id, started_on=WEEK_START),
        ])
        session.flush()
        season = session.scalar(select(Season))
        session.add(Week(season_id=season.id, week_start=WEEK_START, week_end=WEEK_END))
        session.commit()
        yield session


@pytest.fixture
def storage(tmp_path) -> LocalStorage:
    return LocalStorage(tmp_path)


def upload(db, storage, *stems, equity=None, mode="add") -> Submission:
    ann = db.scalar(select(Player).where(Player.name == "Ann"))
    week = db.scalar(select(Week))
    files = [services.Upload(f"{stem}.png", (FIXTURES / f"{stem}.png").read_bytes(), "image/png") for stem in stems]
    submission = services.store_submission(
        db, storage, FixtureReader(), player=ann, week=week, end_equity=equity, notes="", uploads=files, mode=mode,
    )
    progress = services.read_captures(db, storage, FixtureReader(), submission.id)
    assert progress.finished, progress.error
    return submission


def confirm(db, submission: Submission, equity: str = "") -> services.Draft:
    """Confirm the upload as a player would: settle the doubtful cells, type equity or leave it empty."""
    draft = services.build_draft(submission, submission.week)
    view = services.build_confirm_view(draft, submission)
    form = {cell.name: cell.value for row in view.rows for cell in row.cells}
    for row in view.rows:
        for cell in row.cells:
            if cell.flagged:
                form[cell.name] = cell.value or (cell.candidates[0] if cell.candidates else "")
                form[cell.name + ".ok"] = "1"
    form["end_equity"] = equity
    if view.equity.flagged:
        form["end_equity.ok"] = "1"
    parsed = services.parse_confirmation(draft, form, submission.week)
    assert not parsed.errors, parsed.errors
    evaluation = services.evaluate(db, submission.player, submission.week, parsed.rows, parsed.end_equity)
    services.confirm_submission(db, submission, draft, parsed, evaluation)
    return draft


def symbols(db) -> list[str]:
    return [t.symbol for t in db.scalars(select(Trade).order_by(Trade.closing_time, Trade.id))]


def test_a_day_without_equity_saves_the_trades_but_gives_the_week_no_return(db, storage):
    monday = upload(db, storage, "history_1")
    assert monday.pending and monday.latest_batch == 1
    confirm(db, monday)
    assert monday.saved and not monday.finished and not monday.pending
    assert monday.end_equity is None and monday.reconcile_gap is None
    assert symbols(db) == ["TSLA", "MSFT", "TSLA", "AAPL"]  # by closing time

    ctx = services.load_context(db, on=WEEK_START)
    data = services.load_season(db, ctx)
    assert (monday.player_id, monday.week_id) not in data.confirmed  # not scored yet
    assert data.saved(monday.player_id, monday.week_id) is monday
    detail = services.week_detail(db, data, ctx.current)
    ann = next(pw for pw in detail.players if pw.player.name == "Ann")
    assert ann.submission is None and ann.partial is monday and ann.days == 1
    assert ann.ret.return_pct is None and len(ann.trades) == 4
    assert ann.player in detail.missing  # the week is not decided on trades alone


def test_the_next_day_adds_only_new_orders_and_its_equity_finishes_the_week(db, storage):
    monday = upload(db, storage, "history_1")
    confirm(db, monday)
    tuesday = upload(db, storage, "history_2", "account_summary")
    assert tuesday.id == monday.id and tuesday.latest_batch == 2 and tuesday.pending

    draft = services.build_draft(tuesday, tuesday.week)
    assert [c.batch for c in draft.captures] == [2, 2]  # Monday's capture is not put up again
    # Both screenshots show the TSLA sell (saved on Monday) and the cancelled NVDA order.
    assert draft.already_saved == 1
    assert [row.value("symbol") for row in draft.excluded] == []  # NVDA is already kept from Monday
    assert draft.earlier_days == 1
    assert any("already saved on an earlier day" in note for note in draft.notes)
    assert [row.value("symbol") for row in draft.rows] == ["MSFT", "AAPL"]

    confirm(db, tuesday, equity="100244.00")
    # The same six fills as one upload of all three captures (tests/test_confirmation.py).
    assert symbols(db) == ["AAPL", "MSFT", "TSLA", "MSFT", "TSLA", "AAPL"]
    assert tuesday.finished and tuesday.confirmed_batch == 2
    assert [day["batch"] for day in tuesday.checks["days"]] == [1, 2]
    assert "reconciliation" in tuesday.checks

    ctx = services.load_context(db, on=WEEK_START)
    data = services.load_season(db, ctx)
    assert data.confirmed[(tuesday.player_id, tuesday.week_id)] is tuesday
    ann = next(pw for pw in services.week_detail(db, data, ctx.current).players if pw.player.name == "Ann")
    assert ann.ret.return_pct == D("0.244") and ann.days == 2


def test_a_cancelled_order_seen_on_two_days_is_kept_once(db, storage):
    confirm(db, upload(db, storage, "history_1"))
    submission = upload(db, storage, "history_2")
    confirm(db, submission)
    assert [o.symbol for o in submission.unfilled_orders] == ["NVDA"]


def test_starting_the_week_over_drops_the_earlier_days(db, storage):
    confirm(db, upload(db, storage, "history_1"))
    again = upload(db, storage, "history_2", mode="replace")
    assert again.latest_batch == 1 and again.confirmed_batch == 0 and again.confirmed_at is None
    assert db.scalar(select(func.count()).select_from(Trade)) == 0
    assert db.scalar(select(func.count()).select_from(Capture)) == 1


def test_more_captures_before_confirming_join_the_same_upload(db, storage):
    first = upload(db, storage, "history_1")
    second = upload(db, storage, "history_2")
    assert second.latest_batch == 1 and len(second.pending_captures) == 2


def test_discarding_an_upload_keeps_the_days_already_confirmed(db, storage):
    monday = upload(db, storage, "history_1")
    confirm(db, monday)
    upload(db, storage, "history_2")
    assert services.discard_pending(db, storage, monday) is True
    assert not monday.pending and monday.latest_batch == 1
    assert len(monday.captures) == 1 and symbols(db) == ["TSLA", "MSFT", "TSLA", "AAPL"]
    kept = Path(storage.root) / monday.captures[0].stored_path
    assert kept.exists()  # Monday's file stays in storage


def test_discarding_the_only_upload_removes_the_submission(db, storage):
    submission = upload(db, storage, "history_1")
    assert services.discard_pending(db, storage, submission) is False
    assert db.scalar(select(func.count()).select_from(Submission)) == 0
    assert len(list(Path(storage.root).rglob("*.png"))) == 1  # the picture itself stays in the player's memory


def test_equity_typed_on_upload_is_offered_on_the_confirm_page(db, storage):
    submission = upload(db, storage, "history_1", "account_summary", equity=D("100244.00"))
    view = services.build_confirm_view(services.build_draft(submission, submission.week), submission)
    assert view.equity.value == "100,244.00" or view.equity.value.replace(",", "") == "100244.00"


def test_empty_equity_is_allowed_and_a_bad_one_is_not(db, storage):
    submission = upload(db, storage, "history_1")
    draft = services.build_draft(submission, submission.week)
    status, message = services.equity_status(draft, None)
    assert status == "pending" and "keeps the equity of its last saved day" in message
    form = {"end_equity": "-5"}
    assert "end_equity" in services.parse_confirmation(draft, form, submission.week).errors
    assert "end_equity" not in services.parse_confirmation(draft, {"end_equity": ""}, submission.week).errors


def test_a_week_saved_before_day_uploads_still_counts_as_one_confirmed_day(db, storage):
    """Rows migrated by 0009: confirmed, batch 1, confirmed_batch 1, no "days" list."""
    submission = upload(db, storage, "history_1", "history_2", "account_summary")
    confirm(db, submission, equity="100244.00")
    checks = dict(submission.checks)
    checks.pop("days")
    submission.checks = checks
    db.commit()
    ctx = services.load_context(db, on=WEEK_START)
    data = services.load_season(db, ctx)
    ann = next(pw for pw in services.week_detail(db, data, ctx.current).players if pw.player.name == "Ann")
    assert ann.days == 1 and ann.submission is submission
    tuesday = upload(db, storage, "history_2")
    assert tuesday.latest_batch == 2
    confirm(db, tuesday, equity="100244.00")
    assert [day["batch"] for day in tuesday.checks["days"]] == [1, 2]
