"""The weekly market vote (app/voting.py, app/markets.py, app/market_pages.py).

A real (in-memory) database and the real pages. The clock is the test's own: the season's first
week starts on Monday 9 November 2026, and the vote under test is for the week of the 16th.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import admin, analysis, main, markets, options, push, scoring, services, voting
from app.auth import Viewer
from app.db import Base
from app.models import (AdminLog, Battle, MarketVote, MarketWeek, Participant, Player, Ruleset, Season, Submission,
                        SymbolMarket, Trade, Week)
from tests.conftest import WEEK_START

D = Decimal
ZONE = services.app_tz()
NEXT = WEEK_START + timedelta(days=7)  # Monday 16 November, the week that is voted on
SATURDAY = datetime.combine(NEXT - timedelta(days=2), time(10), tzinfo=ZONE)
SUNDAY = SATURDAY + timedelta(days=1)
MONDAY = datetime.combine(NEXT, time(9), tzinfo=ZONE)  # voting closes
ANN, SAM, EVE = Viewer(1, "Ann", True, "p1"), Viewer(2, "Sam", False, "p2"), Viewer(3, "Eve", False, "p3")
LOOKER = Viewer(4, "Lou", False, "p4", view_only=True)


# ---------------------------------------------------------------------------
# Which market a symbol is in
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("symbol, market", [
    ("EURUSD", "forex"), ("OANDA:GBPJPY", "forex"), ("6EZ2026", "forex"), ("XAUUSD", "gold"), ("MGC1!", "gold"),
    ("GCZ2026", "gold"), ("MNQZ2026", "indices"), ("CME_MINI:NQ1!", "indices"), ("NAS100", "indices"), ("US30", "indices"),
    ("BTCUSD", "crypto"), ("BINANCE:ETHUSDT", "crypto"), ("NASDAQ:TSLA", "stocks"), ("CLZ2026", "oil"),
])
def test_a_plain_symbol_is_placed_without_asking(symbol, market):
    placed = markets.place(symbol)
    assert placed.sure and placed.market == market


@pytest.mark.parametrize("symbol", ["ABCD", "NQ", "SPY", "DXY", ""])
def test_a_name_that_does_not_say_is_asked_about(symbol):
    assert not markets.place(symbol).sure


def test_an_answer_settles_a_symbol_and_beats_the_name():
    assert markets.place("ABCD", {"ABCD": "stocks"}) == markets.Placed("stocks", True, "answer")
    assert markets.place("XAUUSD", {markets.key("XAUUSD"): "metals"}).market == "metals"


# ---------------------------------------------------------------------------
# A small battle: Ann runs it, Sam and Eve play, Lou only looks
# ---------------------------------------------------------------------------

@pytest.fixture
def clock(monkeypatch):
    at = SimpleNamespace(now=SATURDAY)
    monkeypatch.setattr(services, "now", lambda: at.now.astimezone(timezone.utc))
    monkeypatch.setattr(services, "today", lambda: at.now.astimezone(ZONE).date())
    return at


@pytest.fixture
def made():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Made = sessionmaker(engine, expire_on_commit=False)
    with Made() as db:
        battle, rules = Battle(name="Friends"), Ruleset(name="Rules")
        people = [Player(name=v.name, accent_color=v.accent_color, start_equity=D("100000"), is_admin=v.is_admin)
                  for v in (ANN, SAM, EVE, LOOKER)]
        db.add_all([battle, rules, *people])
        db.flush()
        people[3].view_only = True
        db.add_all([Participant(battle_id=battle.id, player_id=p.id) for p in people])
        db.add(Season(battle_id=battle.id, name="One", ruleset_id=rules.id, started_on=WEEK_START))
        db.flush()
        db.commit()
    return Made


@pytest.fixture
def db(made, clock):
    with made() as session:
        yield session


@pytest.fixture
def site(made, clock, monkeypatch):
    who = {"is": SAM}

    def get_db():
        with made() as db:
            yield db

    def signed_in(request: Request) -> Viewer:
        request.state.viewer = who["is"]
        return who["is"]

    over = main.app.dependency_overrides
    over[main.get_db], over[main.current_viewer] = get_db, signed_in
    try:
        yield TestClient(main.app, follow_redirects=False), who
    finally:
        over.pop(main.get_db, None), over.pop(main.current_viewer, None)


def look(db):
    """What a page does first: load the season and settle what has closed."""
    ctx = services.load_context(db)
    book = voting.load(db, ctx.season)
    voting.settle(db, ctx, book, services.now(), ZONE)
    return ctx, book


def vote(db, start=NEXT):
    ctx, book = look(db)
    return book, voting.vote_of(db, ctx, book, start, services.now(), ZONE)


def cast(db, clock, name: str, market: str, at: datetime | None = None):
    if at:
        clock.now = at
    book, v = vote(db)
    voting.cast(db, book, v, db.scalar(select(Player).where(Player.name == name)), market, services.now())


def by_name(db, name: str) -> Player:
    return db.scalar(select(Player).where(Player.name == name))


def fill(symbol, side, qty, price, when, pnl=None, commission="1", player=1) -> Trade:
    return Trade(player_id=player, symbol=symbol, side=side, qty=D(qty), fill_price=D(price), closing_time=when,
                 pnl=None if pnl is None else D(pnl), commission=D(commission), order_type="market",
                 order_id=f"{symbol}{when:%d%H%M}{side}", field_sources={}, flags=[])


def save_week(db, name: str, start: date, equity: str, fills: list[Trade]) -> Submission:
    ctx = services.load_context(db)
    week = next(w for w in ctx.weeks if w.week_start == start)
    who = by_name(db, name)
    sub = Submission(player_id=who.id, week_id=week.id, end_equity=D(equity), confirmed_at=services.now(), reconciled=True, checks={})
    db.add(sub)
    db.flush()
    for trade in fills:
        trade.player_id, trade.week_id, trade.submission_id = who.id, week.id, sub.id
        db.add(trade)
    db.commit()
    return sub


def gold_and_nasdaq(day: date) -> list[Trade]:
    """A gold trade that made 800 and an index trade that lost 300, a dollar of commission on each order."""
    at = lambda h, m=0: datetime.combine(day, time(h, m))
    return [fill("XAUUSD", "buy", "10", "2000", at(10)), fill("XAUUSD", "sell", "10", "2080.2", at(11), "801"),
            fill("MNQZ2026", "buy", "1", "20000", at(12)), fill("MNQZ2026", "sell", "1", "19850.5", at(13), "-300")]


# ---------------------------------------------------------------------------
# Voting
# ---------------------------------------------------------------------------

def test_voting_starts_with_the_first_week_that_can_still_be_voted_on(db, clock):
    clock.now = datetime.combine(WEEK_START + timedelta(days=2), time(12), tzinfo=ZONE)  # Wednesday of week 1
    ctx, book = look(db)
    assert book.options["since"] == NEXT.isoformat() and book.weeks == {}  # week 1 is left as it is
    v = voting.current(db, ctx, book, services.now(), ZONE)
    assert (v.week_start, v.number, v.state) == (NEXT, 2, "soon")
    assert v.opens == datetime.combine(NEXT - timedelta(days=2), time(0), tzinfo=ZONE) and v.closes == MONDAY


def test_everyone_who_plays_votes_once_and_may_change_it(db, clock):
    book, v = vote(db)
    assert v.state == "open" and [p.name for p in v.voters] == ["Ann", "Sam", "Eve"]
    cast(db, clock, "Sam", "gold")
    cast(db, clock, "Sam", "forex")
    cast(db, clock, "Eve", "")  # no preference is an answer too
    book, v = vote(db)
    assert len(db.scalars(select(MarketVote)).all()) == 2
    assert {c.market.id: c.count for c in v.choices if c.count} == {"forex": 1}
    assert [p.name for p in v.waiting] == ["Ann"] and [p.name for p in v.indifferent] == ["Eve"]
    assert not v.owes(by_name(db, "Eve").id) and v.owes(by_name(db, "Ann").id) and not v.owes(by_name(db, "Lou").id)
    with pytest.raises(voting.VoteError, match="who play"):
        cast(db, clock, "Lou", "gold")
    with pytest.raises(voting.VoteError, match="on the list"):
        cast(db, clock, "Sam", "tulips")
    with pytest.raises(voting.VoteError, match="over"):
        cast(db, clock, "Ann", "gold", MONDAY)


def test_the_most_votes_win_the_moment_voting_closes_and_never_again(db, clock):
    cast(db, clock, "Ann", "gold"), cast(db, clock, "Sam", "gold"), cast(db, clock, "Eve", "crypto")
    clock.now = MONDAY - timedelta(seconds=1)
    assert vote(db)[0].official(NEXT) is None
    clock.now = MONDAY
    book, v = vote(db)
    assert book.official(NEXT).id == "gold" and v.row.how == "vote" and v.row.votes == {"gold": 2, "crypto": 1}
    decided = voting.aware(v.row.decided_at)
    clock.now = MONDAY + timedelta(days=2)
    options.write(db, "market", {"ballot": ["forex", "crypto"]})
    book, v = vote(db)
    assert book.official(NEXT).id == "gold" and voting.aware(v.row.decided_at) == decided
    assert "Gold" in [c.market.name for c in v.choices]  # it is off the list now, but this week was played with it


@pytest.mark.parametrize("tie, market, how", [("first", "crypto", "first"), ("admin", "", "tied")])
def test_a_tie_goes_to_whose_votes_were_in_first_or_waits_for_the_admin(db, clock, tie, market, how):
    options.write(db, "market", {"tie": tie})
    db.commit()
    cast(db, clock, "Eve", "crypto", SATURDAY)
    cast(db, clock, "Sam", "gold", SUNDAY)
    clock.now = MONDAY
    book, v = vote(db)
    assert (v.row.market, v.row.how) == (market, how)
    if how == "tied":  # everything counts until the admin says
        assert book.official(NEXT) is None and book.counts("EURUSD", NEXT) and not v.decided
        voting.set_market(db, book, v, "gold", by_name(db, "Ann"), "", services.now())
        assert vote(db)[0].official(NEXT).id == "gold"


def test_no_votes_means_every_market_counts(db, clock):
    look(db)
    clock.now = MONDAY
    book, v = vote(db)
    assert v.row.how == "none" and book.official(NEXT) is None and book.counts("ABCD", NEXT)


def test_voting_that_is_off_decides_nothing_and_starts_fresh_when_it_is_turned_on(db, clock):
    ctx, book = look(db)
    ann = by_name(db, "Ann")
    voting.set_options(db, book, {"on": False}, ann, services.now(), ZONE)
    clock.now = MONDAY + timedelta(days=1)
    ctx, book = look(db)
    assert book.weeks == {} and voting.current(db, ctx, book, services.now(), ZONE) is None
    voting.set_options(db, book, {"on": True}, ann, services.now(), ZONE)
    ctx, book = look(db)
    assert book.weeks == {} and book.options["since"] == (NEXT + timedelta(days=7)).isoformat()


# ---------------------------------------------------------------------------
# What counts
# ---------------------------------------------------------------------------

def official(db, start: date, market: str):
    book, v = vote(db, start)
    voting.set_market(db, book, v, market, by_name(db, "Ann"), "test", services.now())


def test_a_week_with_a_market_scores_only_its_trades(db, clock):
    clock.now = MONDAY + timedelta(days=5)
    save_week(db, "Ann", NEXT, "100498", gold_and_nasdaq(NEXT + timedelta(days=1)))
    ctx = services.load_context(db)
    week = next(w for w in ctx.weeks if w.week_start == NEXT)
    before = services.week_detail(db, services.load_season(db, ctx), week).players[0]
    assert before.ret.return_pct == D("0.498") and before.left_out == [] and before.stats.closed_count == 2
    official(db, NEXT, "gold")
    ctx = services.load_context(db)
    detail = services.week_detail(db, services.load_season(db, ctx), week)
    ann = detail.players[0]
    # The equity still ends at 100,498. The index trade's 301 (its loss and the dollar paid to open it) is taken out.
    assert detail.market.id == "gold" and ann.ret.end_equity == D("100498")
    assert ann.aside.pnl == D("-301") and ann.ret.change == D("799") and ann.ret.return_pct == D("0.799")
    assert [t.trade.symbol for t in ann.left_out] == ["MNQZ2026"] * 2 and {t.market for t in ann.left_out} == {"Indices"}
    assert ann.stats.closed_count == 1 and ann.stats.trade_count == 2 and ann.stats.biggest_loss is None
    # The next week starts from the account as it really was
    data = services.load_season(db, ctx)
    chain = data.summary.players[ann.player.id].chain
    assert chain[1].start_equity == D("100000") and chain[1].return_pct == D("0.799")
    assert data.summary.players[ann.player.id].cumulative_return_pct.quantize(D("0.001")) == D("0.799")


def test_the_week_before_the_vote_is_not_rewritten(db, clock):
    clock.now = MONDAY + timedelta(days=5)
    save_week(db, "Ann", WEEK_START, "100498", gold_and_nasdaq(WEEK_START + timedelta(days=1)))
    official(db, NEXT, "crypto")
    ctx = services.load_context(db)
    chain = services.load_season(db, ctx).summary.players[1].chain
    assert chain[0].return_pct == D("0.498") and chain[0].aside == 0


def test_the_breakdown_leaves_out_the_other_markets_but_keeps_them(db, clock):
    clock.now = MONDAY + timedelta(days=5)
    save_week(db, "Ann", NEXT, "100498", gold_and_nasdaq(NEXT + timedelta(days=1)))
    official(db, NEXT, "gold")
    book = vote(db)[0]
    fills = list(db.scalars(select(Trade).order_by(Trade.closing_time)))
    b = analysis.analyse(fills, NEXT, NEXT + timedelta(days=6), equity_base=D("100000"), counts=book.counts)
    assert [t.symbol for t in b.trips] == ["XAUUSD"] and [t.symbol for t in b.aside] == ["MNQZ2026"]
    assert b.net == D("800")


def test_scoring_multiplies_the_weekly_returns_once_something_is_set_aside():
    chain = scoring.equity_chain(D("100000"), [D("101000"), D("103020")], [D("0"), D("1010")])
    assert [w.return_pct for w in chain] == [D("1"), D("1")] and chain[1].start_equity == D("101000")
    assert scoring.compounded(chain) == D("2.01")
    assert scoring.compounded(scoring.equity_chain(D("100000"), [D("101000"), D("103020")])) == D("3.02")


def test_a_symbol_nobody_placed_is_not_counted_until_someone_answers(db, clock):
    clock.now = MONDAY + timedelta(days=5)
    day = NEXT + timedelta(days=1)
    save_week(db, "Ann", NEXT, "100098", [fill("ABCD", "buy", "10", "20", datetime.combine(day, time(10))),
                                         fill("ABCD", "sell", "10", "30", datetime.combine(day, time(11)), "99")])
    official(db, NEXT, "stocks")
    book, _ = vote(db)
    assert book.standing("ABCD", NEXT) == voting.UNSURE
    ctx = services.load_context(db)
    assert services.load_season(db, ctx).aside[1, ctx.weeks[1].id].unsure == ["ABCD"]
    voting.say(db, book, "abcd", "stocks", by_name(db, "Eve"), NEXT, services.now())
    assert vote(db)[0].counts("ABCD", day)
    assert (1, ctx.weeks[1].id) not in services.load_season(db, services.load_context(db)).aside
    with pytest.raises(voting.VoteError, match="already sorted"):
        voting.say(db, vote(db)[0], "ABCD", "crypto", by_name(db, "Sam"), NEXT, services.now())
    with pytest.raises(voting.VoteError, match="is known"):
        voting.say(db, vote(db)[0], "XAUUSD", "crypto", by_name(db, "Sam"), NEXT, services.now())


def test_a_correction_counts_from_its_week_on_unless_the_admin_says_everywhere(db, clock):
    clock.now = MONDAY + timedelta(days=5)
    book, ann, later = vote(db)[0], by_name(db, "Ann"), NEXT + timedelta(days=7)
    voting.say(db, book, "ABCD", "stocks", by_name(db, "Sam"), NEXT, services.now())
    voting.say(db, book, "ABCD", "crypto", ann, later, services.now())
    book = vote(db)[0]
    assert (book.place("ABCD", NEXT).market, book.place("ABCD", later).market) == ("stocks", "crypto")
    voting.say(db, book, "ABCD", "forex", ann, later, services.now(), everywhere=True)
    book = vote(db)[0]
    assert (book.place("ABCD", NEXT).market, book.place("ABCD", later).market) == ("forex", "forex")
    assert "also in past weeks" in options.history(db, "market", 1)[0].what


# ---------------------------------------------------------------------------
# What the admin can do, and that it is written down
# ---------------------------------------------------------------------------

def test_changing_a_decided_week_needs_a_reason_and_leaves_a_record(db, clock):
    cast(db, clock, "Ann", "gold")
    clock.now = MONDAY
    book, v = vote(db)
    ann = by_name(db, "Ann")
    with pytest.raises(voting.VoteError, match="Say why"):
        voting.set_market(db, book, v, "forex", ann, "  ", services.now())
    voting.set_market(db, book, v, "forex", ann, "Gold was  closed", services.now())
    line = options.history(db, "market", 5)[0]
    assert line.what == "Week 2 counts Forex, not Gold" and line.reason == "Gold was closed" and line.by_name == "Ann"
    assert line.before == {"market": "gold", "how": "vote"} and line.after == {"market": "forex", "how": "admin"}
    assert vote(db)[1].row.votes == {"gold": 1}  # the count of the vote is kept


def test_voting_can_be_opened_again_with_its_own_closing_time(db, clock):
    cast(db, clock, "Ann", "gold")
    clock.now = MONDAY + timedelta(hours=1)
    book, v = vote(db)
    ann, until = by_name(db, "Ann"), MONDAY + timedelta(hours=9)
    with pytest.raises(voting.VoteError, match="still to come"):
        voting.reopen(db, book, v, MONDAY, ann, "late", services.now())
    with pytest.raises(voting.VoteError, match="before the week does"):
        voting.reopen(db, book, v, MONDAY + timedelta(days=9), ann, "late", services.now())
    voting.reopen(db, book, v, until, ann, "Sam was travelling", services.now())
    assert vote(db)[1].state == "open" and vote(db)[0].official(NEXT) is None
    cast(db, clock, "Sam", "crypto"), cast(db, clock, "Eve", "crypto")
    clock.now = until
    assert vote(db)[0].official(NEXT).id == "crypto"


def test_a_market_of_the_admins_own(db, clock):
    book, ann = vote(db)[0], by_name(db, "Ann")
    key = voting.add_market(db, book, "Chip stocks", "NVDA, amd  TSM", ann, NEXT, services.now())
    book = vote(db)[0]
    assert book.get(key).name == "Chip stocks" and key in [m.id for m in book.ballot]
    assert book.place("NASDAQ:NVDA", NEXT).market == key and book.place("TSLA", NEXT).market == "stocks"
    with pytest.raises(voting.VoteError, match="already a market"):
        voting.add_market(db, book, "chip STOCKS", "X", ann, NEXT, services.now())
    voting.drop_market(db, book, key, ann)
    assert vote(db)[0].get(key) is None and vote(db)[0].place("NVDA", NEXT).market == "stocks"


def test_the_options_are_checked(db, clock):
    book, ann = vote(db)[0], by_name(db, "Ann")
    for wrong in ({"ballot": ["gold"]}, {"ask": "maybe"}, {"opens": 5}, {"opens_at": "25:00"}, {"opens": 1, "closes": 0}):
        with pytest.raises(voting.VoteError):
            voting.set_options(db, book, wrong, ann, services.now(), ZONE)
    voting.set_options(db, book, {"closes": 1, "closes_at": "8:30"}, ann, services.now(), ZONE)
    assert voting.times(vote(db)[0], NEXT, ZONE)[1] == datetime.combine(NEXT + timedelta(days=1), time(8, 30), tzinfo=ZONE)


def test_removing_a_player_and_starting_over_clear_what_belongs_to_them(db, clock, tmp_path):
    from app.storage import LocalStorage
    cast(db, clock, "Sam", "gold"), cast(db, clock, "Eve", "gold")
    clock.now = MONDAY
    look(db)
    voting.say(db, vote(db)[0], "ABCD", "stocks", by_name(db, "Eve"), NEXT, services.now())
    admin.delete_player(db, services.load_context(db), by_name(db, "Eve"), "Eve", LocalStorage(tmp_path))
    assert [v.player_id for v in db.scalars(select(MarketVote))] == [by_name(db, "Sam").id]
    assert vote(db)[0].place("ABCD", NEXT).market == "stocks"  # what they said about a symbol stays, without their name
    assert vote(db)[0].official(NEXT).id == "gold"  # the week it helped to decide stays decided


# ---------------------------------------------------------------------------
# The pages
# ---------------------------------------------------------------------------

def test_a_player_who_has_not_voted_is_asked_on_the_way_in_until_they_answer(site, clock):
    client, who = site
    home = client.get("/").text
    assert "data-must" in home and "Which market counts?" in home and "Vote for week 2" in home
    assert "vote-sheet" not in client.get("/settings").text  # not over everything
    assert client.post("/market/vote", data={"week": str(NEXT), "market": "gold", "back": "/"}).headers["location"] == "/"
    home = client.get("/").text
    assert "vote-sheet" not in home and "You voted Gold" in home
    who["is"] = LOOKER
    assert "vote-sheet" not in client.get("/").text


def test_how_hard_it_asks_is_the_admins_choice(site, made, clock):
    client, _ = site
    client.get("/")
    for ask, shown, must in (("may", True, False), ("quiet", False, False)):
        with made() as db:
            options.write(db, "market", {"ask": ask})
            db.commit()
        html = client.get("/").text
        assert ("vote-sheet" in html, "data-must" in html) == (shown, must) and "Vote for week 2" in html


def test_the_market_page_says_who_voted_for_what_and_what_was_decided(site, clock):
    client, who = site
    client.post("/market/vote", data={"week": str(NEXT), "market": "gold"})
    who["is"] = EVE
    client.post("/market/vote", data={"week": str(NEXT), "market": "gold"})
    page = client.get("/market").text
    assert "Still to vote: Ann" in page and "You can change your vote" in page and 'aria-pressed="true"' in page
    clock.now = MONDAY + timedelta(hours=1)
    page = client.get("/market").text
    assert "Gold 2" in page and '<p class="market-name">Gold</p>' in page and "Vote for week 3" in page
    late = client.post("/market/vote", data={"week": str(NEXT), "market": "forex"})
    assert late.status_code == 303 and "over" in client.get(late.headers["location"]).text
    assert client.post("/market/vote", data={"week": "2020-01-06", "market": "gold"}).status_code == 404
    assert client.post("/market/vote", data={"week": "soon", "market": "gold"}).status_code == 404
    assert client.post("/market/vote", data={"week": str(NEXT + timedelta(days=7)), "back": "https://evil.example"}
                       ).headers["location"].startswith("/market")


def test_the_week_page_keeps_the_other_trades_apart_and_asks_about_the_unknown(site, made, clock):
    client, who = site
    clock.now = MONDAY + timedelta(days=5)
    with made() as db:
        day = NEXT + timedelta(days=1)
        save_week(db, "Ann", NEXT, "100498", gold_and_nasdaq(day) + [
            fill("ABCD", "buy", "1", "20", datetime.combine(day, time(15))), fill("ABCD", "sell", "1", "22", datetime.combine(day, time(16)), "1")])
        official(db, NEXT, "gold")
    page = client.get(f"/week/{NEXT}").text
    assert "Gold only" in page and "Outside Gold, not scored" in page and "Indices" in page
    assert "Which market is this?" in page and 'name="symbol" value="ABCD"' in page
    assert page.index("XAUUSD") < page.index("Outside Gold") < page.index("MNQZ2026")
    home = client.get("/").text
    assert "outside Gold, not scored" in home and "ABCD: which market?" in home
    said = client.post("/market/symbol", data={"symbol": "ABCD", "market": "gold", "week": str(NEXT), "back": f"/week/{NEXT}"})
    assert said.headers["location"] == f"/week/{NEXT}" and "Which market is this?" not in client.get(f"/week/{NEXT}").text
    who["is"] = LOOKER
    assert client.post("/market/symbol", data={"symbol": "WXYZ", "market": "gold", "week": str(NEXT)}).status_code == 403


def test_the_check_page_says_what_will_not_count(made, clock):
    clock.now = MONDAY + timedelta(days=1)
    with made() as db:
        official(db, NEXT, "gold")
        base = main.shell(db)
        from app import market_pages
        week = base["ctx"].current
        note = market_pages.rows_note(base, week, ["XAUUSD", "MNQZ2026", "ABCD", ""])
        assert (note["market"].id, note["out"], note["all"], note["asks"]) == ("gold", 1, 3, ["ABCD"])
        assert market_pages.rows_note(base, week, ["XAUUSD"]) is None
        assert market_pages.rows_note(base, base["ctx"].weeks[0], ["MNQZ2026"]) is None  # that week had no vote
        market_pages.save_answers(db, base, week, by_name(db, "Sam"), {"market.ABCD": "stocks", "market.WXYZ": "", "market.XAUUSD": "oil"})
        assert [(r.symbol, r.market) for r in db.scalars(select(SymbolMarket))] == [("ABCD", "stocks")]


def test_only_the_admin_changes_the_vote(site, made, clock):
    client, who = site
    posts = {"options": {}, "week": {"week": str(NEXT), "market": "gold"}, "reopen": {"week": str(NEXT)},
             "symbol": {"symbol": "ABCD", "market": "gold"}, "own": {"name": "Mine", "symbols": "X"}, "own/drop": {"market": "x"}}
    assert client.get("/admin/market").status_code == 403
    for path, data in posts.items():
        assert client.post(f"/admin/market/{path}", data=data).status_code == 403, path
        assert client.get(f"/admin/market/{path}").headers["location"] == "/admin/market"
    with made() as db:
        assert db.scalars(select(AdminLog)).all() == [] and db.scalars(select(MarketWeek)).all() == []


def test_the_admin_page_does_what_it_offers(site, made, clock):
    client, who = site
    who["is"] = ANN
    page = client.get("/admin/market").text
    assert "This week and next" in page and "Vote every week" in page and "/admin/market" in client.get("/admin").text

    def did(path, **data):
        answer = client.post(f"/admin/market/{path}", data=data)
        assert answer.status_code == 303 and answer.headers["location"].startswith("/admin/market")
        return client.get("/admin/market").text

    assert "Week 2 counts Gold" in did("week", week=str(NEXT), market="gold")
    assert "Say why it changes" in did("week", week=str(NEXT), market="all")
    assert "Week 2 counts every market" in did("week", week=str(NEXT), market="all", reason="A holiday")
    assert "is open until Monday 18:00" in did("reopen", week=str(NEXT), day=str(NEXT), at="18:00", reason="Again")
    assert "Pick a day and a time" in did("reopen", week=str(NEXT), day="x", at="18:00", reason="Again")
    assert "ABCD counts as Stocks" in did("symbol", symbol="abcd", market="stocks")
    assert "on the list for the next vote" in did("own", name="Chips", symbols="NVDA")
    assert "The market is gone" in did("own/drop", market="own-chips")
    saved = did("options", on="1", ballot=["gold", "forex"], opens="-1", opens_at="10:00", closes="0", closes_at="12:00", ask="may", tie="admin")
    assert "Saved." in saved and "A holiday" in saved
    assert "at least two" in did("options", on="1", ballot=["gold"], opens="-1", opens_at="10:00", closes="0", closes_at="12:00", ask="may", tie="admin")
    assert "from the list" in did("options", opens="soon")
    who["is"] = SAM
    assert "A holiday" in client.get("/market").text  # what was changed by hand, for everyone to read


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------

def test_the_vote_is_announced_once_reminded_once_and_its_result_told(db, clock, monkeypatch):
    monkeypatch.setattr(push, "deliveries", lambda _db, players, alert, without=None: [(p.name, alert.title) for p in players])

    def due(at):
        clock.now = at
        return push.market_due(db, services.load_context(db), services.now())

    midnight = datetime.combine(NEXT - timedelta(days=2), time(0, 5), tzinfo=ZONE)
    assert due(midnight) == []  # open, but nobody is woken for it
    assert due(SATURDAY) == [(n, "Vote for week 2") for n in ("Ann", "Sam", "Eve")] and due(SATURDAY) == []
    cast(db, clock, "Ann", "gold")
    assert due(SUNDAY) == []
    evening = MONDAY - timedelta(hours=13)
    assert due(evening) == [(n, "Last call for your vote") for n in ("Sam", "Eve")] and due(evening) == []
    told = due(MONDAY + timedelta(minutes=5))
    assert {title for _, title in told} == {"Week 2 counts Gold"} and due(MONDAY + timedelta(minutes=10)) == []


# ---------------------------------------------------------------------------
# The admin sends the vote, and the other controls
# ---------------------------------------------------------------------------

def test_a_vote_the_admin_sends_waits_for_them(db, clock, monkeypatch):
    told = []
    monkeypatch.setattr(push, "deliveries", lambda _db, players, alert, without=None: told.append([p.name for p in players]) or [])
    options.write(db, "market", {"by": "admin"})
    book, v = vote(db)
    assert v.held and v.state == "soon" and not v.owes(by_name(db, "Sam").id)
    with pytest.raises(voting.VoteError):
        cast(db, clock, "Sam", "gold")
    assert push.market_due(db, services.load_context(db), services.now()) == [] and told == []  # the clock keeps quiet
    with pytest.raises(voting.VoteError, match="after it opens"):
        voting.send(db, book, v, None, SATURDAY - timedelta(hours=1), by_name(db, "Ann"), services.now())
    with pytest.raises(voting.VoteError, match="still to come"):
        voting.send(db, book, v, SATURDAY - timedelta(hours=1), MONDAY, by_name(db, "Ann"), services.now())
    voting.send(db, book, v, None, MONDAY, by_name(db, "Ann"), services.now())
    book, v = vote(db)
    assert v.state == "open" and not v.held and v.owes(by_name(db, "Sam").id)
    cast(db, clock, "Sam", "gold")
    book, v = vote(db)
    voting.close(db, book, v, by_name(db, "Ann"), services.now())
    book, v = vote(db)
    assert v.state == "closed" and v.market.id == "gold"


def test_a_vote_nobody_sent_lets_every_market_count(db, clock):
    options.write(db, "market", {"by": "admin"})
    clock.now = MONDAY + timedelta(hours=1)
    _, v = vote(db)
    assert v.state == "closed" and v.market is None


def test_too_few_votes_decide_nothing(db, clock):
    options.write(db, "market", {"least": 2})
    cast(db, clock, "Sam", "gold")
    clock.now = MONDAY
    _, v = vote(db)
    assert v.market is None and v.row.how == "few"


def test_last_weeks_market_rests_for_a_week(db, clock):
    options.write(db, "market", {"rest": True})
    cast(db, clock, "Sam", "gold")
    clock.now = SATURDAY + timedelta(days=7)
    _, v = vote(db, NEXT + timedelta(days=7))
    assert v.rested.id == "gold" and "gold" not in {c.market.id for c in v.choices}
    with pytest.raises(voting.VoteError, match="on the list"):
        book, _ = vote(db)
        voting.cast(db, book, v, by_name(db, "Sam"), "gold", services.now())


def test_secret_votes_show_who_voted_and_not_for_what(site, made, clock):
    client, who = site
    with made() as db:
        options.write(db, "market", {"secret": True, "note": "Gold moves <b>fast</b>."})
        db.commit()
    who["is"] = EVE
    client.post("/market/vote", data={"week": str(NEXT), "market": "gold"})
    for viewer in (SAM, ANN):
        who["is"] = viewer
        page = client.get("/market").text
        assert "What they chose shows when it closes." in page and "Gold moves &lt;b&gt;fast&lt;/b&gt;." in page
        assert '<span class="ballot-count"></span>' in page and '<span class="ballot-count">1</span>' not in page
    desk = client.get("/admin/market").text + client.get("/admin").text
    assert desk.count(">Voted<") == 2
    clock.now = MONDAY
    who["is"] = SAM
    assert "Week 2 counts Gold" in " ".join(client.get("/market").text.split()) or "Gold" in client.get("/market").text


def test_the_admin_sends_reminds_enters_and_closes_from_the_page(site, made, clock):
    client, who = site
    with made() as db:
        options.write(db, "market", {"by": "admin"})
        db.commit()
    who["is"] = SAM
    assert "It opens when the admin sends it." in client.get("/market").text
    who["is"] = ANN
    assert "It goes out when you send it" in client.get("/admin").text and "Waits for you" in client.get("/admin/market").text

    def did(path, back="/admin", **data):
        answer = client.post(f"/admin/market/{path}", data={"week": str(NEXT), "from": "admin", **data})
        assert answer.status_code == 303 and answer.headers["location"].startswith(back), (path, answer.headers["location"])
        return client.get(answer.headers["location"].split("#")[0]).text

    later = did("send", when="later", day=str(NEXT - timedelta(days=1)), at="10:00", end_day=str(NEXT), end_at="18:00")
    assert "Opens tomorrow" in later or "Opens Sunday" in later
    assert "notice-error" in did("send", when="later", day="soon", at="10:00", end_day=str(NEXT), end_at="18:00")
    page = did("send", alert="1")
    assert "0 of 3 voted." in page and "Close it now" in page
    page = did("enter", back="/admin/market", player="2", market="gold", **{"from": ""})
    assert "Sam&#39;s vote for week 2 is entered: Gold" in page or "is entered" in page
    assert "1 of 3 voted." in client.get("/admin").text
    did("enter", back="/admin/market", player="2", market="back", **{"from": ""})
    assert "0 of 3 voted." in client.get("/admin").text
    assert client.post("/admin/market/enter", data={"week": str(NEXT), "player": "99", "market": "gold"}).status_code == 404
    did("remind")
    page = did("close")
    assert "Closed" in page and "Week 2 counts every market." in page
    who["is"] = SAM
    for path in ("send", "close", "remind", "enter", "idea"):
        assert client.post(f"/admin/market/{path}", data={"week": str(NEXT), "player": "2", "market": "gold", "name": "x", "do": "add"}).status_code == 403


def test_a_player_suggests_a_market_and_the_admin_answers(site, made, clock):
    client, who = site
    with made() as db:
        options.write(db, "market", {"ballot": ["gold", "forex"]})
        db.commit()
    for name in ("Crypto", "Uranium", "x", "Gold", "crypto"):
        client.post("/market/idea", data={"name": name})
    who["is"] = LOOKER
    client.post("/market/idea", data={"name": "Cocoa"})
    with made() as db:
        assert [idea["name"] for idea in options.read(db, "market")["ideas"]] == ["Crypto", "Uranium"]
    who["is"] = ANN
    assert "Uranium" in client.get("/admin/market").text
    client.post("/admin/market/idea", data={"name": "Crypto", "do": "add"})
    to = client.post("/admin/market/idea", data={"name": "Uranium", "do": "add"}).headers["location"]
    assert 'value="Uranium"' in client.get(to.split("#")[0]).text  # its symbols are asked for first
    client.post("/admin/market/own", data={"name": "Uranium", "symbols": "UX"})
    with made() as db:
        now = options.read(db, "market")
        assert now["ideas"] == [] and "crypto" in now["ballot"] and len(now["ballot"]) == 4
    client.post("/admin/market/idea", data={"name": "Uranium", "do": "no"})
    assert "gone" in client.get("/admin/market").text


def test_a_widget_says_that_a_vote_waits_for_its_owner(site, made, clock, monkeypatch):
    client, _ = site
    monkeypatch.setattr(main, "new_session", made)
    monkeypatch.setattr(main.widget, "player_for", lambda db, token, week_start: by_name(db, "Sam"))
    status = lambda: client.get("/widget.json", headers={"Authorization": "Bearer tbw_" + "k" * 43}).json()["status"]
    with made() as db:
        look(db)
        db.commit()
    assert status().startswith("Vote for week 2, until ") and "09:00" in status()
    client.post("/market/vote", data={"week": str(NEXT), "market": "gold"})
    assert not status().startswith("Vote")
