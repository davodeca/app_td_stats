"""Challenges in the database: started, followed, recognised in saved trades, kept on the profile."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import admin, advice, challenge, challenges, rulebook, services
from app.challenges import ChallengeError
from app.db import Base
from app.models import Battle, Challenge, Participant, Player, Ruleset, Season, Submission, Trade
from tests.test_challenge import trade

D = Decimal
TODAY = date(2026, 12, 29)
MONDAY = date(2026, 12, 7)


def fill_battle(session):
    """Ann and Sam, on 50,000 each, since the end of November."""
    battle, rules = Battle(name="Friends"), Ruleset(name="Rules")
    ann = Player(name="Ann", accent_color="p1", start_equity=D(50000), is_admin=True, chart_tz="Europe/Sofia")
    sam = Player(name="Sam", accent_color="p2", start_equity=D(50000), chart_tz="Europe/Sofia")
    session.add_all([battle, rules, ann, sam])
    session.flush()
    session.add_all([Participant(battle_id=battle.id, player_id=p.id) for p in (ann, sam)])
    session.add(Season(battle_id=battle.id, name="One", ruleset_id=rules.id, started_on=date(2026, 11, 30)))
    session.commit()


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(services, "today", lambda: TODAY)
    monkeypatch.setattr(challenges, "utcnow", lambda: datetime(2026, 12, 29, 12, tzinfo=timezone.utc))
    with Session(engine, expire_on_commit=False) as session:
        fill_battle(session)
        yield session


def player(db, name="Ann") -> Player:
    return db.scalar(select(Player).where(Player.name == name))


def save(db, who, day, *results, reconciled=True, **kw):
    """Saved trades on a day: each result is one long of 1 MNQ closed for that many dollars."""
    ctx = services.load_context(db)
    week = next(w for w in ctx.weeks if w.week_start <= day <= w.week_end)
    sub = db.scalar(select(Submission).where(Submission.player_id == who.id, Submission.week_id == week.id))
    if sub is None:
        sub = Submission(player_id=who.id, week_id=week.id, end_equity=D(50000), latest_batch=1, confirmed_batch=1,
                         confirmed_at=datetime(2026, 12, 28, tzinfo=timezone.utc))
        db.add(sub)
    sub.reconciled = reconciled
    kw.setdefault("stop", 300)
    for index, result in enumerate(results):
        for fill in trade(day, result, hour=16 + index, **kw):
            sub.trades.append(Trade(
                player_id=who.id, week_id=week.id, symbol=fill.symbol, side=fill.side, order_type="market", qty=fill.qty,
                fill_price=fill.fill_price, commission=fill.commission, closing_time=fill.closing_time,
                stop_loss=fill.stop_loss, flags=[],
            ))
    db.commit()


def topstep(db, who, started=MONDAY, **kw):
    firm = rulebook.firm("topstep")
    program = firm.programs[0]
    return challenges.start(db, who, firm, program, program.size_of(50000), started, **kw)


def look(db, row):
    rec = challenges.records(db, db.get(Player, row.player_id))
    challenges.refresh(db, rec.player, rec)
    return challenges.evaluate(rec, row)


def all_yes(view):
    return {c.kind: True for c in view.report.asks}


# ---------------------------------------------------------------------------

def test_a_started_challenge_keeps_the_rules_of_that_day(db, monkeypatch):
    row = topstep(db, player(db))
    assert row.status == "running" and row.rules["read"] and row.rules["clock"]["tz"] == "America/Chicago"
    assert look(db, row).changes == []
    firm = rulebook.firm("topstep")
    old = [dict(r) for r in row.rules["rules"]]
    next(r for r in old if r["k"] == "target")["text"] = "Make $2,500 (5%)."
    row.rules = {**row.rules, "rules": old}
    db.commit()
    assert look(db, row).changes == [("Make $2,500 (5%).", "Make $3,000 (6%).")]
    assert firm.id == row.firm_id


def test_progress_comes_from_the_saved_trades_and_follows_them(db):
    ann = player(db)
    row = topstep(db, ann)
    save(db, ann, MONDAY, 700, -200)
    view = look(db, row)
    assert view.report.pnl == 500 and view.result["progress"] == 16 and row.result["pnl"] == "500.00"
    save(db, ann, MONDAY + timedelta(days=1), 400)
    assert look(db, row).report.pnl == 900
    for one in db.scalars(select(Trade).where(Trade.player_id == ann.id)).all()[-2:]:
        db.delete(one)
    db.commit()
    assert look(db, row).report.pnl == 500  # nothing is kept that the trades no longer say


def test_goals_reached_waits_for_answers_then_passes(db):
    ann = player(db)
    row = topstep(db, ann)
    for n in range(4):
        save(db, ann, MONDAY + timedelta(days=n), 800)
    view = look(db, row)
    assert row.status == "met" and view.report.asks and row.finished_on == MONDAY + timedelta(days=3)
    with pytest.raises(ChallengeError):
        challenges.put_on_profile(db, row)
    done = challenges.answer(db, challenges.records(db, ann), row, all_yes(view))
    assert row.status == "passed" and done.result["level"] == "declared"
    challenges.put_on_profile(db, row)
    assert row.on_profile
    # The next stage begins the day after, with the same size.
    after = challenges.begin_next(db, ann, look(db, row))
    assert after.stage_name != row.stage_name and after.started_on == MONDAY + timedelta(days=4)
    assert after.previous_id == row.id and after.origin == "next"
    assert challenges.begin_next(db, ann, look(db, row)).id == after.id  # once


def test_a_no_ends_it_by_the_players_own_word(db):
    ann = player(db)
    row = topstep(db, ann)
    for n in range(4):
        save(db, ann, MONDAY + timedelta(days=n), 800)
    view = challenges.answer(db, challenges.records(db, ann), row, {"conduct": False})
    assert row.status == "failed" and "You said" in view.report.ended_by.detail


def test_an_answer_stands_only_for_the_trades_it_was_given_for(db):
    ann = player(db)
    row = topstep(db, ann)
    save(db, ann, MONDAY, 500)
    rec = challenges.records(db, ann)
    challenges.answer(db, rec, row, {"conduct": True})
    assert "conduct" not in [c.kind for c in look(db, row).report.asks]
    save(db, ann, MONDAY + timedelta(days=1), 500)
    assert "conduct" in [c.kind for c in look(db, row).report.asks]


def test_a_week_that_does_not_add_up_is_said(db):
    ann = player(db)
    row = topstep(db, ann, started=date(2026, 11, 30))
    save(db, ann, MONDAY, 500, reconciled=False)
    told = next(c for c in look(db, row).report.checks if c.kind == "records").detail
    assert "Week of Nov 30 has no saved trades" in told and "Week of Dec 7 does not add up" in told


def test_breaking_the_floor_says_which_rule_and_when(db):
    ann = player(db)
    row = topstep(db, ann)
    save(db, ann, MONDAY, -900, -1200, stop=1500)
    view = look(db, row)
    assert row.status == "failed" and view.result["ended_by"]["name"] == "Maximum loss"
    assert "Dec 7" in view.result["ended_by"]["detail"]


def test_casual_challenges_take_the_players_figures_and_refuse_nonsense(db):
    ann = player(db)
    row = challenges.start_casual(db, ann, {"preset": "own", "target": "3,5", "max_loss": "10", "min_days": "1"}, MONDAY)
    assert row.mode == "casual" and row.rules["rules"][0]["amount"] == "1750"
    save(db, ann, MONDAY, 1000, 900, stop=None)
    view = look(db, row)
    assert row.status == "passed" and not view.report.asks
    for bad in ({"target": "0"}, {"target": "abc"}, {"target": "5", "max_loss": ""}, {"target": "5", "max_loss": "200"}):
        with pytest.raises(ChallengeError):
            challenges.start_casual(db, ann, {"preset": "own", **bad}, MONDAY)


def test_only_so_many_at_once_and_never_someone_elses(db):
    ann, sam = player(db), player(db, "Sam")
    rows = [topstep(db, ann) for _ in range(challenges.MOST_RUNNING)]
    with pytest.raises(ChallengeError):
        topstep(db, ann)
    challenges.stop(db, rows[0])
    topstep(db, ann)
    with pytest.raises(LookupError):
        challenges.own(db, sam, rows[1].id)


# ---------------------------------------------------------------------------
# Recognition and fits
# ---------------------------------------------------------------------------

def test_saved_trades_that_meet_a_challenge_are_recognised(db):
    ann = player(db)
    for n in range(5):
        save(db, ann, MONDAY + timedelta(days=n), 700)
    assert challenges.found(db, ann) == []  # nothing worked out yet
    notes = challenges.study(db, ann)
    offers = challenges.found(db, ann)
    assert notes["found"] and offers
    assert "topstep" in {o.firm.id for o in offers}
    pick = next(o for o in offers if o.firm.id == "topstep")
    assert pick.data["verdict"] == "met" and pick.data["asks"] >= 1 and D(pick.data["pnl"]) >= 3000
    row = challenges.take_found(db, ann, pick.key)
    assert row.origin == "found" and look(db, row).status == "met"
    assert "topstep" not in {o.firm.id for o in challenges.found(db, ann)}  # followed now
    challenges.put_away(db, ann)
    assert challenges.found(db, ann) == []


def test_too_little_profit_is_not_recognised(db):
    ann = player(db)
    save(db, ann, MONDAY, 200, -100)
    challenges.study(db, ann)
    assert challenges.found(db, ann) == []


def test_findings_are_worked_out_again_only_when_the_trades_change(db, monkeypatch):
    ann = player(db)
    save(db, ann, MONDAY, 200)
    first = challenges.study(db, ann)["key"]
    monkeypatch.setattr(challenges, "_find", lambda rec: pytest.fail("worked out twice"))
    assert challenges.study(db, ann)["key"] == first
    monkeypatch.undo()
    save(db, ann, MONDAY + timedelta(days=1), 100)
    assert not challenges.studied(challenges.records(db, ann))


def busy(db, who, results):
    """Three trades a day over four weeks."""
    for n, day in enumerate(MONDAY - timedelta(days=7) + timedelta(days=7 * w + d) for w in range(4) for d in range(5)):
        if day < TODAY:
            save(db, who, day, *results[n % len(results)])


def test_fits_explain_themselves_and_do_not_follow_profit_alone(db):
    ann, sam = player(db), player(db, "Sam")
    busy(db, ann, [(200, -100, 150), (180, 90, -120)])
    busy(db, sam, [(3000, -2600, 100), (-2400, 2900, 60)])  # the same kind of profit, with wild days
    calm = {o.data["level"] for o in _fits(db, ann)}
    wild = _fits(db, sam)
    assert "good" in calm
    topstep_ = next(o for o in wild if o.firm.id == "topstep")
    assert topstep_.data["level"] == "poor" and topstep_.problems
    assert any("deepest fall" in text for text, fix in topstep_.problems) and all(fix for _, fix in topstep_.problems[:1])


def _fits(db, who):
    challenges.study(db, who)
    return challenges.fits(who)


def test_an_estimate_needs_enough_trades_and_follows_the_results(db):
    ann, sam = player(db), player(db, "Sam")
    firm = rulebook.firm("topstep")
    program = firm.programs[0]
    rules = rulebook.rules_for(firm, program, program.first, program.size_of(50000))
    save(db, ann, MONDAY, 100)
    assert advice.odds(challenges.records(db, ann).book, rules, program.clock, D(1), program.markets) is None
    busy(db, ann, [(200, -100, 150), (180, 90, -120)])
    busy(db, sam, [(-200, 100, -150), (-180, -90, 120)])
    up = advice.odds(challenges.records(db, ann).book, rules, program.clock, D(1), program.markets)
    down = advice.odds(challenges.records(db, sam).book, rules, program.clock, D(1), program.markets)
    assert up.passed >= 80 and down.passed <= 10 and up.from_trades >= 30
    assert up.passed + up.failed + up.unfinished == 100 or up.passed + up.failed >= 100


def test_starts_replay_the_recorded_days(db):
    ann = player(db)
    busy(db, ann, [(500, -100, 300)])
    firm = rulebook.firm("topstep")
    program = firm.programs[0]
    rules = rulebook.rules_for(firm, program, program.first, program.size_of(50000))
    tried = advice.starts(challenges.records(db, ann).book, rules, program.clock, D(50000), D(1), program.markets)
    assert tried.reached > 5 and tried.failed == 0 and tried.typical_days == 5
    assert tried.total == tried.reached + tried.unfinished


# ---------------------------------------------------------------------------
# Profile, real results, admin
# ---------------------------------------------------------------------------

def test_the_profile_counts_what_the_breakdown_counts(db):
    ann = player(db)
    busy(db, ann, [(200, -100, 150), (180, 90, -120)])
    row = challenges.start_casual(db, ann, {"preset": "easy"}, date(2026, 11, 30))
    page = challenges.profile(db, ann, services.load_season(db, services.load_context(db)))
    assert page.b.count == len([leg for leg in page.rec.book.legs if leg.closed]) == 60
    assert page.curve[-1][1] == page.b.net == sum(leg.net for leg in page.rec.book.legs)
    assert page.challenges[0].row.id == row.id
    reached = {m.name: m.day for m in page.milestones}
    assert reached["50 closed trades"] and reached["20 trades in a row with a stop"]
    waiting = next(m for m in page.milestones if m.name == "100 closed trades")
    assert waiting.day is None and waiting.have == 60


def test_an_empty_profile_opens(db):
    page = challenges.profile(db, player(db), services.load_season(db, services.load_context(db)))
    assert page.b.count == 0 and page.best_day is None and page.curve == []


def test_a_real_result_is_checked_by_someone_else(db):
    ann, sam = player(db), player(db, "Sam")
    row = topstep(db, ann)
    with pytest.raises(ChallengeError):  # no picture yet
        challenges.check_proof(db, sam, row, "")
    row.proof_path = "proofs/x.png"
    mark = challenges.proof_mark(row)
    with pytest.raises(ChallengeError):  # nobody confirms their own
        challenges.check_proof(db, ann, row, mark)
    assert look(db, row).proof == "picture"
    row.proof_path = "proofs/y.png"
    with pytest.raises(ChallengeError):  # another picture took its place after Sam opened the page
        challenges.check_proof(db, sam, row, mark)
    assert look(db, row).proof == "picture"
    challenges.check_proof(db, sam, row, challenges.proof_mark(row))
    assert look(db, row).proof == "real"


def test_a_season_reset_keeps_what_is_on_a_profile_and_drops_the_rest(db):
    ann = player(db)
    kept = topstep(db, ann)
    for n in range(4):
        save(db, ann, MONDAY + timedelta(days=n), 800)
    challenges.answer(db, challenges.records(db, ann), kept, all_yes(look(db, kept)))
    challenges.put_on_profile(db, kept)
    topstep(db, ann)
    admin.reset_season(db, services.load_context(db), None)
    db.expire_all()
    left = list(db.scalars(select(Challenge)))
    assert [row.id for row in left] == [kept.id]
    view = look(db, left[0])
    assert view.report is None and view.status == "passed" and view.result["pnl"] == "3200.00"


def test_a_deleted_player_takes_their_challenges_along(db):
    sam = player(db, "Sam")
    topstep(db, sam)
    admin.delete_player(db, services.load_context(db), sam, "Sam", None)
    assert list(db.scalars(select(Challenge))) == []


def test_the_chart_zone_must_exist(db):
    ann = player(db)
    challenges.set_zone(db, ann, "America/New_York")
    assert challenges.zone_of(ann) == "America/New_York"
    with pytest.raises(ChallengeError):
        challenges.set_zone(db, ann, "Mars/Olympus")
    choices = challenges.zone_choices(ann)
    assert choices[0] == ("America/New_York", "New York (UTC−5)")
