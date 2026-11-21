"""Round trips, risk figures and the plain-language flags of the trade breakdown."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app import analysis, scoring
from tests.conftest import WEEK_END, WEEK_START

D = Decimal
MON = datetime(2026, 11, 9, 10, 0)


def fill(symbol, side, qty, price, minutes, commission="0", pnl=None, order_type="market"):
    return SimpleNamespace(
        symbol=symbol, side=side, qty=D(qty), fill_price=D(price),
        commission=None if commission is None else D(commission),
        pnl=None if pnl is None else D(pnl), closing_time=MON + timedelta(minutes=minutes),
        order_type=order_type, flags=[],
    )


def run(fills, equity="100000", **kw):
    return analysis.analyse(fills, WEEK_START, WEEK_END, D(equity), **kw)


# -- trips -------------------------------------------------------------------

def test_one_long_round_trip():
    b = run([fill("AAPL", "buy", "10", "100", 0, "1"), fill("AAPL", "sell", "10", "110", 30, "1")])
    (trip,) = b.trips
    assert (trip.side, trip.entries, trip.exits, trip.peak) == ("long", 1, 1, D(10))
    assert (trip.entry_price, trip.exit_price) == (D(100), D(110))
    # 100 gross on the close, less 1 commission there, less 1 commission to open
    assert trip.net == D(98)
    assert trip.held == timedelta(minutes=30)
    assert trip.move_pct == D(10)
    assert trip.size_pct == D(1)  # 10 x 100 against 100,000
    assert trip.account_pct == D("0.098")
    assert b.net == D(98) and b.commission == D(2)


def test_scaling_in_and_out_is_one_trip_with_weighted_prices():
    b = run([
        fill("ES", "sell", "1", "200", 0),
        fill("ES", "sell", "3", "204", 5),
        fill("ES", "buy", "2", "198", 10),
        fill("ES", "buy", "2", "196", 20),
    ])
    (trip,) = b.trips
    assert trip.side == "short" and trip.peak == D(4)
    assert trip.entry_price == D(203)  # (200 + 3 x 204) / 4
    assert trip.exit_price == D(197)
    assert trip.net == D(24)  # 6 points x 4
    assert {"scaled_in", "scaled_out"} <= set(trip.tags)


def test_a_flip_ends_one_trip_and_opens_the_next():
    b = run([
        fill("BTC", "buy", "1", "100", 0),
        fill("BTC", "sell", "3", "90", 10),  # closes 1 long at a 10 loss, opens 2 short
        fill("BTC", "buy", "2", "80", 20),  # closes the short: +20
    ])
    first, second = b.trips
    assert (first.side, first.net) == ("long", D(-10))
    assert (second.side, second.entry_price, second.net) == ("short", D(90), D(20))
    assert second.opened_at == first.closed_at


def test_trip_pnl_matches_the_scorer_per_fill_pnl():
    fills = [
        fill("A", "buy", "5", "10", 0, "0.5"),
        fill("A", "sell", "5", "12", 9, "0.5", pnl="9.40"),  # the capture's own P&L column wins
        fill("B", "sell", "2", "50", 3, "0.2"),
        fill("B", "buy", "2", "55", 40, "0.2"),
    ]
    stats = scoring.week_stats(fills, WEEK_START, WEEK_END)
    b = run(fills)
    assert sum(t.realised for t in b.trips) == stats.closed_pnl
    assert b.net == stats.closed_pnl - stats.opening_commission


def test_position_carried_in_from_last_week_uses_its_real_entry():
    last_week = SimpleNamespace(**{**vars(fill("NVDA", "buy", "4", "100", 0)),
                                   "closing_time": datetime(2026, 11, 6, 15, 0)})
    b = run([last_week, fill("NVDA", "sell", "4", "90", 60)])
    (trip,) = b.trips
    assert trip.net == D(-40) and "carried" in trip.tags


def test_trips_closed_before_the_window_are_left_out_and_open_ones_listed():
    before = datetime(2026, 11, 5, 12, 0)
    old = [SimpleNamespace(**{**vars(fill("X", "buy", "1", "10", 0)), "closing_time": before}),
           SimpleNamespace(**{**vars(fill("X", "sell", "1", "11", 0)), "closing_time": before + timedelta(hours=1)})]
    b = run(old + [fill("Y", "buy", "3", "20", 0)])
    assert b.trips == []
    assert [t.symbol for t in b.open_trips] == ["Y"]
    assert b.open_trips[0].size == D(3)
    assert [f.code for f in b.flags] == ["only_open"]


def test_fills_after_the_window_are_ignored():
    later = SimpleNamespace(**{**vars(fill("Z", "sell", "1", "30", 0)), "closing_time": datetime(2026, 11, 17, 9, 0)})
    b = run([fill("Z", "buy", "1", "20", 0), later])
    assert b.trips == [] and b.open_trips[0].symbol == "Z"


# -- aggregate figures ---------------------------------------------------------

def trips_from(results, minutes_apart=30, hold=10, symbol="AAA"):
    """One long trip per result (in money), each 100 units at a price of 100."""
    fills, t = [], 0
    for result in results:
        fills.append(fill(symbol, "buy", "100", "100", t))
        fills.append(fill(symbol, "sell", "100", str(D(100) + D(result) / 100), t + hold))
        t += minutes_apart
    return fills


def test_ratios_drawdown_and_streaks():
    b = run(trips_from([300, -100, -200, 400, -100, -100, -100, 500, 200, -100]))
    assert (b.count, b.wins, b.losses) == (10, 4, 6)
    assert b.net == D(700)
    assert b.win_rate == D(40)
    assert b.profit_factor == D(1400) / D(700)
    assert b.expectancy == D(70)
    assert b.avg_win == D(350) and b.avg_loss == D(-700) / 6
    assert b.payoff == D(350) / (D(700) / 6)
    # peak 100,300 after trip 1, low 100,000 after trip 3; later 100,300 -> 100,000 again
    assert b.max_drawdown == D(300)
    assert b.loss_streak == 3 and b.win_streak == 2
    assert b.best.number == 8 and "biggest_win" in b.best.tags
    assert b.worst.number == 3 and "biggest_loss" in b.worst.tags
    assert not b.small and b.enough


def test_long_short_symbol_and_day_tables():
    fills = trips_from([100, -50], symbol="AAA") + [
        fill("BBB", "sell", "10", "50", 200), fill("BBB", "buy", "10", "45", 230),
    ]
    b = run(fills)
    assert (b.long.trips, b.long.wins, b.long.net) == (2, 1, D(50))
    assert (b.short.trips, b.short.net) == (1, D(50))
    assert [(r.symbol, r.trips) for r in b.by_symbol] == [("AAA", 2), ("BBB", 1)]
    assert [(d.day, d.trips) for d in b.by_day] == [(date(2026, 11, 9), 3)]


def test_no_trips_gives_empty_figures_not_errors():
    b = run([])
    assert b.count == 0 and b.win_rate is None and b.profit_factor is None and b.flags == []


# -- flags ---------------------------------------------------------------------

def codes(b):
    return [f.code for f in b.flags]


def test_small_samples_say_not_enough_data():
    assert codes(run(trips_from([100, -50])))[0] == "not_enough"
    assert "small_sample" in codes(run(trips_from([100, -50, 30, 20])))


def test_a_large_single_loss_is_flagged_with_its_share_of_the_account():
    b = run(trips_from([100, 200, -3000, 50]))
    flag = next(f for f in b.flags if f.code == "large_loss")
    assert flag.level == "warn" and "3.00% of the account" in flag.text and "trip 3" in flag.text
    assert "large_loss" in b.worst.tags
    assert "loss_ate_wins" in codes(b)
    assert codes(run(trips_from([100, -6000, 50])))[:2] == ["severe_loss", "loss_ate_wins"]


def test_small_losses_are_said_to_be_small():
    assert "losses_small" in codes(run(trips_from([100, -50, 80])))


def test_losers_held_longer_than_winners():
    fills, t = [], 0
    for result, hold in [(100, 5), (120, 5), (90, 5), (-80, 60), (-60, 60), (-70, 60)]:
        fills += [fill("A", "buy", "100", "100", t), fill("A", "sell", "100", str(D(100) + D(result) / 100), t + hold)]
        t += 120
    b = run(fills)
    flag = next(f for f in b.flags if f.code == "held_losers")
    assert "12.0× longer" in flag.text


def test_bigger_size_straight_after_a_loss():
    b = run([
        fill("A", "buy", "10", "100", 0), fill("A", "sell", "10", "95", 10),  # loss, size 1%
        fill("B", "buy", "30", "100", 20), fill("B", "sell", "30", "101", 40),  # 20 min later, 3%
        fill("C", "buy", "10", "100", 200), fill("C", "sell", "10", "102", 210),  # long after: no tag
    ])
    second, third = b.trips[1], b.trips[2]
    assert {"after_loss", "bigger_after_loss"} <= set(second.tags)
    assert "after_loss" not in third.tags
    assert "size_after_loss" in codes(b)


def test_negative_edge_and_positive_edge():
    assert "negative_edge" in codes(run(trips_from([50, -100, 40, -120, -90])))
    assert "edge" in codes(run(trips_from([300, 200, -100, 250, -50, 100, 150, -80, 90, 60])))


def test_stop_exits_and_commission_drag():
    fills = []
    for i, result in enumerate([-50, -60, -40, 30]):
        exit_type = "stop" if result < 0 else "limit"
        fills += [fill("A", "buy", "100", "100", i * 30, "5"),
                  fill("A", "sell", "100", str(D(100) + D(result) / 100), i * 30 + 10, "5", order_type=exit_type)]
    b = run(fills)
    assert "stops" in codes(b)
    assert all("stop_exit" in t.tags for t in b.trips if t.net < 0)
    assert "commission" in codes(b)  # 40 commission against at most 30 gross profit


def test_unreconciled_week_is_flagged_first():
    b = run(trips_from([100, -50, 80]), reconciled=False)
    assert b.flags[0].code == "unreconciled"


def test_style_describes_pace_and_direction():
    b = run(trips_from([100, -50, 80], hold=3))
    assert b.style == "Scalping: most trips last minutes; almost all long; 1 symbol."


def test_describe_hold():
    assert analysis.describe_hold(timedelta(seconds=42)) == "42 s"
    assert analysis.describe_hold(timedelta(minutes=12)) == "12 min"
    assert analysis.describe_hold(timedelta(hours=3, minutes=30)) == "3.5 h"
    assert analysis.describe_hold(timedelta(days=2, hours=2, minutes=24)) == "2.1 days"
    assert analysis.describe_hold(None) == "—"
