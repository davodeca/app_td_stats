"""return_pct chain, winners, season table, FIFO pairing and per-trade stats."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import scoring
from tests.conftest import WEEK_END, WEEK_START
from tests.test_checks import fills_from

D = Decimal


def fill(symbol, side, qty, price, when, commission="0", pnl=None, flags=()):
    """A plain row, not an ORM object: the scorer only needs these attributes."""
    return SimpleNamespace(
        symbol=symbol, side=side, qty=D(qty), fill_price=D(price),
        commission=None if commission is None else D(commission),
        pnl=None if pnl is None else D(pnl), closing_time=when, flags=list(flags),
    )


# -- weekly return -----------------------------------------------------------

def test_return_pct():
    assert scoring.return_pct(D("100000"), D("104210")) == D("4.21")
    assert scoring.return_pct(D("100000"), D("98920")) == D("-1.08")
    assert scoring.return_pct(D("100000"), D("100000")) == 0
    with pytest.raises(ValueError):
        scoring.return_pct(D("0"), D("100"))


def test_return_pct_across_a_multi_week_chain():
    ends = [D("102000"), D("100980"), None, D("103504.50")]
    chain = scoring.equity_chain(D("100000"), ends)
    # week 1 starts from the player's start_equity
    assert (chain[0].start_equity, chain[0].return_pct) == (D("100000"), D("2"))
    # week 2 starts from week 1's end equity, not from the original 100,000
    assert (chain[1].start_equity, chain[1].return_pct) == (D("102000"), D("-1"))
    # week 3 was skipped: no figure, and the equity carries over untouched
    assert (chain[2].start_equity, chain[2].end_equity, chain[2].return_pct) == (D("100980"), None, None)
    # week 4 starts from the last confirmed equity, two weeks back
    assert (chain[3].start_equity, chain[3].return_pct) == (D("100980"), D("2.5"))
    # the season figure is compounded, which is not the sum of the weekly figures (3.5)
    assert scoring.cumulative_return_pct(D("100000"), ends) == D("3.5045")
    assert scoring.cumulative_return_pct(D("100000"), [None, None]) is None


def test_week_winner():
    assert scoring.week_winner({1: D("2.0"), 2: D("1.5")}) == 1
    assert scoring.week_winner({1: D("-3.0"), 2: D("-1.5")}) == 2
    assert scoring.week_winner({1: D("1.5"), 2: D("1.5")}) is None  # level
    assert scoring.week_winner({1: D("1.5"), 2: None}) is None  # someone has not submitted
    assert scoring.week_winner({1: D("1.5")}) is None  # nobody to beat
    assert scoring.week_winner({1: D("1"), 2: D("3"), 3: D("2")}) == 2  # N participants


def test_season_table_weeks_won_streak_and_ranking():
    summary = scoring.season_summary(
        {1: D("100000"), 2: D("100000")},
        {
            1: [D("102000"), D("100980"), None, D("103504.50")],  # +2.00, -1.00, none, +2.50
            2: [D("101000"), D("102515"), D("103000"), D("103515")],  # +1.00, +1.50, +0.47, +0.50
        },
    )
    assert summary.winners == [1, 2, None, 1]
    assert summary.decided == [True, True, False, True]
    one, two = summary.players[1], summary.players[2]
    assert one.outcomes == ["won", "lost", None, "won"]
    assert (one.weeks_won, one.streak) == (2, 1)
    assert two.outcomes == ["lost", "won", None, "lost"]
    assert (two.weeks_won, two.streak) == (1, 0)
    assert one.cumulative_return_pct == D("3.5045")
    assert two.cumulative_return_pct == D("3.515")
    assert summary.ranking == [2, 1]  # ranked by cumulative return, not by weeks won


def test_a_week_without_data_neither_extends_nor_breaks_a_streak():
    summary = scoring.season_summary(
        {1: D("100000"), 2: D("100000")},
        {1: [D("101000"), None, D("103000")], 2: [D("100500"), D("100600"), D("100700")]},
    )
    assert summary.players[1].outcomes == ["won", None, "won"]
    assert summary.players[1].streak == 2


def test_season_table_for_three_participants():
    summary = scoring.season_summary(
        {1: D("1000"), 2: D("1000"), 3: D("1000")},
        {1: [D("1010")], 2: [D("1030")], 3: [D("1020")]},
    )
    assert summary.winners == [2]
    assert summary.ranking == [2, 3, 1]


# -- FIFO pairing ------------------------------------------------------------

def test_fifo_closes_oldest_lots_first():
    fills = [
        fill("X", "buy", 10, 100, datetime(2026, 11, 9, 10)),
        fill("X", "buy", 10, 110, datetime(2026, 11, 9, 11)),
        fill("X", "sell", 15, 120, datetime(2026, 11, 10, 10)),
    ]
    closures = scoring.pair_fifo(fills)
    assert list(closures) == [2]
    closure = closures[2]
    assert closure.closed_qty == D("15") and closure.direction == 1
    assert closure.gross == D("250")  # 10 x (120-100) + 5 x (120-110)
    assert closure.entry_price == D("1550") / D("15")
    assert scoring.open_positions(fills) == {"X": D("5")}


def test_fifo_flip_from_long_to_short_and_back():
    fills = [
        fill("X", "buy", 10, 100, datetime(2026, 11, 9, 10)),
        fill("X", "sell", 15, 105, datetime(2026, 11, 9, 11)),  # closes 10, opens a short of 5
        fill("X", "buy", 5, 100, datetime(2026, 11, 9, 12)),  # closes the short
    ]
    closures = scoring.pair_fifo(fills)
    assert closures[1].closed_qty == D("10") and closures[1].gross == D("50") and closures[1].direction == 1
    assert closures[2].closed_qty == D("5") and closures[2].gross == D("25") and closures[2].direction == -1
    assert scoring.open_positions(fills) == {}


def test_fifo_uses_time_order_and_keeps_symbols_apart():
    fills = [
        fill("X", "sell", 10, 120, datetime(2026, 11, 10, 10)),  # listed first, happened last
        fill("Y", "sell", 10, 50, datetime(2026, 11, 9, 9)),
        fill("X", "buy", 10, 100, datetime(2026, 11, 9, 10)),
    ]
    closures = scoring.pair_fifo(fills)
    assert list(closures) == [0] and closures[0].gross == D("200")


# -- per-trade statistics ----------------------------------------------------

def test_week_stats_for_the_sample_week(unique_rows):
    stats = scoring.week_stats(fills_from(unique_rows), WEEK_START, WEEK_END, reconciled=True)
    assert stats.trade_count == 6
    assert stats.closed_count == 3
    assert stats.win_rate == D(2) / D(3) * 100
    assert stats.avg_win == D("354.00")  # (369 + 339) / 2
    assert stats.avg_loss == D("-461.00")
    assert stats.biggest_win == D("369.00")
    assert stats.biggest_loss == D("-461.00")
    assert stats.total_commission == D("6.00")
    assert stats.most_traded_symbol == "AAPL"  # three symbols tie on 2 fills; alphabetical
    assert stats.partial == {}


def test_a_position_opened_last_week_is_paired_when_it_closes_this_week():
    fills = [
        fill("X", "buy", 10, 100, datetime(2026, 11, 5, 10), commission="1"),  # previous week
        fill("X", "sell", 10, 108, datetime(2026, 11, 10, 10), commission="1"),
    ]
    stats = scoring.week_stats(fills, WEEK_START, WEEK_END)
    assert stats.trade_count == 1 and stats.closed_count == 1
    assert stats.closed_pnl == D("79")  # 80 gross minus this fill's commission
    assert stats.opening_commission == 0  # last week's commission belongs to last week


def test_pnl_column_is_used_when_the_capture_had_one():
    fills = [
        fill("X", "buy", 10, 100, datetime(2026, 11, 9, 10)),
        fill("X", "sell", 10, 108, datetime(2026, 11, 10, 10), pnl="77.50"),
    ]
    assert scoring.week_stats(fills, WEEK_START, WEEK_END).closed_pnl == D("77.50")


def test_unreliable_stats_are_marked_partial_not_shown_as_exact():
    fills = [
        fill("X", "buy", 10, 100, datetime(2026, 11, 9, 10), commission=None),
        fill("X", "sell", 10, 108, datetime(2026, 11, 10, 10), commission=None),
    ]
    missing = scoring.week_stats(fills, WEEK_START, WEEK_END, reconciled=True)
    assert "total_commission" in missing.partial and "win_rate" in missing.partial
    assert "2 of 2" in missing.partial["total_commission"]

    fills = [
        fill("X", "buy", 10, 100, datetime(2026, 11, 9, 10)),
        fill("X", "sell", 10, 108, datetime(2026, 11, 10, 10)),
    ]
    gap = scoring.week_stats(fills, WEEK_START, WEEK_END, reconciled=False)
    assert set(gap.partial) == set(scoring.PNL_STATS)
    assert "did not reconcile" in gap.partial["win_rate"]

    fills[1].flags.append("pnl_mismatch")
    mismatch = scoring.week_stats(fills, WEEK_START, WEEK_END, reconciled=True)
    assert "does not match" in mismatch.partial["avg_win"]


def test_a_week_with_no_closed_trades_has_no_win_rate():
    fills = [fill("X", "buy", 10, 100, datetime(2026, 11, 9, 10), commission="1")]
    stats = scoring.week_stats(fills, WEEK_START, WEEK_END)
    assert stats.trade_count == 1 and stats.closed_count == 0
    assert stats.win_rate is None and stats.avg_win is None
    assert stats.opening_commission == D("1")
    assert scoring.week_stats([], date(2026, 11, 9), date(2026, 11, 15)).trade_count == 0


# -- when the breakdown opens -------------------------------------------------

def test_the_breakdown_opens_at_fridays_us_market_close(monkeypatch):
    from datetime import datetime, timedelta, timezone

    from app import services
    from app.models import Week

    november = Week(id=1, season_id=1, week_start=date(2026, 11, 16), week_end=date(2026, 11, 22))
    july = Week(id=2, season_id=1, week_start=date(2026, 7, 13), week_end=date(2026, 7, 19))
    # 16:00 in New York: 21:00 UTC in winter time, 20:00 UTC in summer time.
    assert services.breakdown_opens(november).astimezone(timezone.utc) == datetime(2026, 11, 20, 21, 0, tzinfo=timezone.utc)
    assert services.breakdown_opens(july).astimezone(timezone.utc) == datetime(2026, 7, 17, 20, 0, tzinfo=timezone.utc)

    close = services.breakdown_opens(november)
    monkeypatch.setattr(services, "now", lambda: close - timedelta(seconds=1))
    assert not services.breakdown_open(november) and services.breakdown_open(july)
    ctx = SimpleNamespace(weeks=[july, november], current=november, rules=services.control.Rules())
    assert services.latest_open_week(ctx) is july  # mid-week, the newest open breakdown is last week's
    monkeypatch.setattr(services, "now", lambda: close)
    assert services.breakdown_open(november) and services.latest_open_week(ctx) is november
    monkeypatch.setattr(services, "now", lambda: datetime(2026, 7, 1, tzinfo=timezone.utc))
    assert services.latest_open_week(ctx) is november  # nothing open yet: the current week says when
