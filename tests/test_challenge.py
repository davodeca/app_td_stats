"""The challenge engine: what recorded trades prove, what they cannot, and when it all counts as passed."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

import pytest

from app import challenge, rulebook
from app.challenge import ledger, market_of, run

D = Decimal
SOFIA = "Europe/Sofia"
CHICAGO = {"tz": "America/Chicago", "start": "17:00", "flat_by": "15:10"}
CHART = rulebook.CASUAL_CLOCK


@dataclass
class Fill:
    symbol: str
    side: str
    qty: Decimal
    fill_price: Decimal
    closing_time: datetime
    commission: Optional[Decimal] = D(0)
    pnl: Optional[Decimal] = None
    order_type: str = "market"
    stop_loss: Optional[Decimal] = None
    take_profit: Optional[Decimal] = None
    stop_price: Optional[Decimal] = None
    placing_time: Optional[datetime] = None
    flags: Optional[list] = None


def trade(day, result, hour=16, minutes=10, symbol="MNQH2027", qty=1, stop=None, commission=0, flags=None):
    """One long of `qty` that makes `result` dollars. MNQ moves 2 dollars a point."""
    from app.instruments import point_value
    start = datetime(2026, 12, day, hour) if isinstance(day, int) else datetime.combine(day, datetime.min.time()).replace(hour=hour)
    entry = D(25000)
    points = D(result) / (point_value(symbol) * qty)
    level = None if stop is None else entry - D(stop) / (point_value(symbol) * qty)
    return [
        Fill(symbol, "buy", D(qty), entry, start, D(commission), stop_loss=level, flags=flags),
        Fill(symbol, "sell", D(qty), entry + points, start + timedelta(minutes=minutes), D(commission)),
    ]


def rules(**kinds):
    """Rules in stored form. target=3000, max_loss=(2000, 'eod', 0) and so on."""
    out = []
    for kind, value in kinds.items():
        rule = {"k": kind, "name": rulebook.KINDS[kind][0], "group": rulebook.KINDS[kind][1]}
        rule.update(value if isinstance(value, dict) else {"amount": str(value)})
        rule["text"] = rulebook.describe(rule, D(50000))
        out.append(rule)
    return out


def check(trades, clock=CHICAGO, started=date(2026, 12, 1), **kinds):
    options = {k: kinds.pop(k) for k in ("scale", "markets", "gaps", "today", "said", "denied", "simple") if k in kinds}
    fills = [fill for pair in trades for fill in pair]
    return run(ledger(fills, [], SOFIA), rules(**kinds), clock, D(50000), started, **options)


def state(report, kind):
    return next(c for c in report.checks if c.kind == kind)


EOD = {"amount": "2000", "mode": "eod", "lock": 0}


# ---------------------------------------------------------------------------
# The ledger
# ---------------------------------------------------------------------------

def test_the_ledger_moves_the_same_money_as_the_breakdown():
    fills = [
        Fill("MNQH2027", "buy", D(2), D(100), datetime(2026, 12, 1, 10), D("1.2")),
        Fill("MNQH2027", "buy", D(1), D(110), datetime(2026, 12, 1, 11), D("0.6")),
        Fill("MNQH2027", "sell", D(1), D(120), datetime(2026, 12, 1, 12), D("0.6")),
        Fill("MNQH2027", "sell", D(4), D(130), datetime(2026, 12, 1, 13), D("2.4")),  # closes 2, opens a short of 2
        Fill("MNQH2027", "buy", D(2), D(90), datetime(2026, 12, 2, 13), D("1.2")),
        Fill("BTCUSD", "buy", D("0.5"), D(90000), datetime(2026, 12, 2, 14), D(5)),
    ]
    book = ledger(fills, [], SOFIA)
    from app.analysis import build_trips
    closed, still = build_trips(fills)
    assert {(leg.trip.symbol, leg.opened): leg.net for leg in book.legs} == {
        **{(t.symbol, t.opened_at): t.net for t in closed}, ("BTCUSD", datetime(2026, 12, 2, 14)): D(-5)}
    assert [size for _, size in book.legs[0].sizes] == [2, 3, 2, 0]
    assert [size for _, size in book.legs[1].sizes] == [2, 0]
    assert book.closed_count == 2


@pytest.mark.parametrize("symbol, market", [
    ("CME_MINI:MNQH2027", "futures"), ("NQ1!", "futures"), ("BITSTAMP:BTCUSD", "crypto"), ("ETHUSDT.P", "crypto"),
    ("EURUSD", "forex"), ("OANDA:XAUUSD", "metals"), ("US100", "indices"), ("NASDAQ:AAPL", "stocks"), ("SOLUSD", "crypto"),
])
def test_what_a_symbol_is(symbol, market):
    assert market_of(symbol) == market


def test_a_firms_day_starts_when_the_firm_says():
    book = ledger([], [], SOFIA)
    # 00:30 in Sofia is 16:30 in Chicago: still that afternoon. 01:30 is 17:30: the next trading day.
    assert book.day(datetime(2026, 12, 2, 0, 30), CHICAGO) == date(2026, 12, 1)
    assert book.day(datetime(2026, 12, 2, 1, 30), CHICAGO) == date(2026, 12, 2)
    assert book.day(datetime(2026, 12, 2, 0, 30), {"tz": "Etc/UTC", "start": "00:00"}) == date(2026, 12, 1)
    assert book.day(datetime(2026, 12, 2, 0, 30), CHART) == date(2026, 12, 2)
    morning = {"tz": SOFIA, "start": "09:30"}
    assert book.day(datetime(2026, 12, 2, 9, 0), morning) == date(2026, 12, 1)


# ---------------------------------------------------------------------------
# Passing
# ---------------------------------------------------------------------------

def test_passed_needs_every_goal_and_nothing_left_open():
    trades = [trade(1, 1500, stop=400), trade(2, 1600, stop=400)]
    report = check(trades, target=3000, max_loss=EOD, min_days={"n": 2}, consistency={"pct": 55, "of": "target", "effect": "more"})
    assert report.verdict == "passed" and report.level == "measured"
    assert report.pnl == 3100 and report.finished == datetime(2026, 12, 2, 16, 10)
    assert [c.state for c in report.goals] == ["met", "met", "met"]


def test_a_trade_without_a_stop_leaves_a_question_not_a_pass():
    trades = [trade(1, 1500), trade(2, 1600, stop=400)]
    report = check(trades, target=3000, max_loss=EOD)
    assert report.verdict == "met"
    floor = state(report, "max_loss")
    assert floor.state == "ask" and floor.legs == [1]
    assert "−$2,000 open, 1000 points against you" in floor.detail  # 1 MNQ, 2 dollars a point
    answered = check(trades, target=3000, max_loss=EOD, said=["max_loss"])
    assert answered.verdict == "passed" and answered.level == "declared"


def test_an_answer_of_no_fails_the_challenge_where_the_trades_cannot_say():
    trades = [trade(1, 1500), trade(2, 1600, stop=400)]
    report = check(trades, target=3000, max_loss=EOD, denied=["max_loss"])
    assert report.verdict == "failed" and report.ended_by.kind == "max_loss"
    assert state(report, "max_loss").detail == "You said this rule was broken."
    # A rule the trades already answer is not open to an answer.
    measured = check([trade(1, 1500, stop=400), trade(2, 1600, stop=400)], target=3000, max_loss=EOD, denied=["max_loss"])
    assert measured.verdict == "passed"


@pytest.mark.parametrize("symbol, market, markets, answer", [
    ("MNQH2027", "futures", ("futures",), "yes"), ("MNQH2027", "futures", ("indices", "forex"), "twin"),
    ("GCG2027", "futures", ("metals",), "twin"), ("CLG2027", "futures", ("indices", "forex"), "no"),
    ("BTCUSD", "crypto", ("futures",), "no"), ("MNQH2027", "futures", (), "yes"),
])
def test_a_future_counts_at_a_cfd_firm_that_has_the_same_market(symbol, market, markets, answer):
    assert challenge.offered(symbol, market, markets) == answer


def test_a_stop_further_than_the_floor_proves_nothing():
    report = check([trade(1, 3100, stop=2500)], target=3000, max_loss=EOD)
    assert state(report, "max_loss").state == "ask"


def test_trades_after_the_pass_do_not_undo_it():
    trades = [trade(1, 1500, stop=100), trade(2, 1600, stop=100), trade(3, -2500, stop=100)]
    report = check(trades, target=3000, max_loss=EOD)
    assert report.verdict == "passed" and report.pnl == 3100 and report.trades == 2


def test_the_target_alone_is_not_enough():
    report = check([trade(1, 3200, stop=100)], target=3000, max_loss=EOD, min_days={"n": 2})
    assert report.verdict == "running"
    assert state(report, "target").state == "met" and state(report, "min_days").state == "going"
    assert "1 of 2 days" in state(report, "min_days").detail


def test_a_big_day_raises_the_target():
    kinds = dict(target=3000, max_loss=EOD, consistency={"pct": 50, "of": "profit", "effect": "more"})
    report = check([trade(1, 2400, stop=100), trade(2, 700, stop=100)], **kinds)
    assert report.verdict == "running" and report.needed == 4800
    assert "77% of the profit" in state(report, "consistency").detail and "$4,800" in state(report, "consistency").detail
    done = check([trade(1, 2400, stop=100), trade(2, 700, stop=100), trade(3, 1700, stop=100)], **kinds)
    assert done.verdict == "passed"


def test_winning_days_and_best_days_together():
    kinds = dict(target=1000, max_loss=EOD, win_days={"n": 3, "min_profit": "150"})
    trades = [trade(1, 900, stop=50), trade(2, 100, stop=50), trade(3, 200, stop=50)]
    assert check(trades, **kinds).verdict == "running"  # the 100 is no winning day here
    assert check(trades + [trade(4, 150, stop=50)], **kinds).verdict == "passed"
    spread = dict(target=1000, max_loss=EOD, spread={"pct": 80, "days": 3})
    assert check([trade(1, 1000, stop=50), trade(2, 300, stop=50)], **spread).verdict == "running"
    assert check([trade(1, 1000, stop=50), trade(2, 300, stop=50), trade(3, 500, stop=50)], **spread).verdict == "passed"


def test_an_unprinted_target_is_never_reached():
    report = check([trade(1, 90000, stop=100)], target={"amount": None, "unclear": "Chosen at checkout."}, max_loss=EOD)
    assert report.verdict == "running" and state(report, "target").state == "open"


def test_a_position_still_open_holds_the_pass_back():
    opening = [Fill("ESH2027", "buy", D(1), D(6000), datetime(2026, 12, 2, 15), stop_loss=D(5998))]
    fills = [f for pair in (trade(1, 1500, stop=50), trade(2, 1600, stop=50)) for f in pair] + opening
    report = run(ledger(fills, [], SOFIA), rules(target=3000, max_loss=EOD), CHICAGO, D(50000), date(2026, 12, 1))
    assert report.verdict == "running" and report.open_legs


# ---------------------------------------------------------------------------
# Failing: which rule, when, and what it did
# ---------------------------------------------------------------------------

def test_the_end_of_day_floor_follows_the_best_close_and_then_stops():
    # Best close +1,500, so the floor stands at -500 the next day.
    report = check([trade(1, 1500), trade(2, -2000)], target=3000, max_loss=EOD)
    assert report.verdict == "failed" and report.ended_by.kind == "max_loss"
    assert "$500 below the start on Wed Dec 2, 16:10. The floor was $500 below the start." in report.ended_by.detail
    # Same day: the close has not happened yet, so the floor has not moved.
    assert check([trade(1, 1500, hour=15), trade(1, -2000, hour=17)], target=3000, max_loss=EOD).verdict == "running"
    # Once the best close passes +2,000 the floor stays at the start.
    up = [trade(1, 1500), trade(2, 1400), trade(3, -2800)]
    assert check(up, target=9000, max_loss=EOD).verdict == "running"
    assert check(up + [trade(4, -100)], target=9000, max_loss=EOD).verdict == "failed"


def test_each_way_of_measuring_the_floor():
    trades = [trade(1, 1500, hour=15), trade(1, -2000, hour=17)]
    assert check(trades, target=3000, max_loss={"amount": "2000", "mode": "static"}).verdict == "running"
    assert check(trades, target=3000, max_loss={"amount": "2000", "mode": "closed"}).verdict == "failed"
    assert check(trades, target=3000, max_loss={"amount": "2000", "mode": "live"}).verdict == "failed"


def test_a_floor_the_page_leaves_open_is_neither_kept_nor_broken():
    trades = [trade(1, 1500, stop=50), trade(2, -2000, stop=2100)]
    report = check(trades, target=3000, max_loss={"amount": "2000", "mode": "static", "unclear": "It may move."})
    assert report.verdict == "running" and state(report, "max_loss").state == "open"
    down = check([trade(1, -2100)], target=3000, max_loss={"amount": "2000", "unclear": "Not said."})
    assert down.verdict == "failed"  # under every reading


def test_a_daily_loss_ends_the_account_or_only_the_day():
    trades = [trade(1, -600, hour=15), trade(1, -500, hour=16), trade(1, 900, hour=17), trade(2, 300)]
    ends = check(trades, target=3000, max_loss=EOD, daily_loss={"amount": "1000", "effect": "fail"})
    assert ends.verdict == "failed" and ends.ended_by.kind == "daily_loss" and "$1,100" in ends.ended_by.detail
    pauses = check(trades, target=3000, max_loss=EOD, daily_loss={"amount": "1000", "effect": "pause"})
    assert pauses.verdict == "running"
    assert pauses.skipped == [3] and pauses.pnl == -800  # the later win that day could not have happened
    assert "stopped on Dec 1" in state(pauses, "daily_loss").detail


def test_going_quiet_or_running_out_of_time():
    quiet = check([trade(1, 100), trade(12, 100)], target=3000, max_loss=EOD, inactivity={"n": 7})
    assert quiet.verdict == "failed" and quiet.ended_by.kind == "inactivity" and "11 days" in quiet.ended_by.detail
    later = check([trade(1, 100)], target=3000, max_loss=EOD, inactivity={"n": 7}, today=date(2026, 12, 20))
    assert later.verdict == "failed"
    late = check([trade(1, 100)], target=3000, max_loss=EOD, time_limit={"n": 30}, today=date(2027, 1, 5))
    assert late.verdict == "failed" and late.ended_by.kind == "time_limit"
    assert check([trade(1, 100)], target=3000, max_loss=EOD, time_limit={"n": None}, today=date(2027, 9, 5)).verdict == "running"


# ---------------------------------------------------------------------------
# Trades outside the rules
# ---------------------------------------------------------------------------

def test_a_trade_held_past_the_close_counts_only_if_it_lost():
    # 23:00 in Sofia is 15:00 in Chicago; ten hours later is long past 15:10.
    gain, loss = trade(1, 800, hour=23, minutes=600, stop=50), trade(3, -300, hour=23, minutes=600, stop=400)
    report = check([gain, loss], target=3000, max_loss=EOD, overnight={"ok": False})
    held = state(report, "overnight")
    assert held.state == "broken" and held.legs == [1, 2]
    assert report.pnl == -300 and report.not_counted == [1]
    assert check([gain], target=3000, max_loss=EOD, overnight={"ok": True}).pnl == 800


def test_the_weekend_is_saturday_on_the_firms_clock():
    friday = date(2026, 12, 4)
    report = check([trade(friday, 500, hour=16, minutes=60 * 66, stop=50)], target=3000, max_loss=EOD, weekend={"ok": False})
    assert state(report, "weekend").state == "broken" and report.pnl == 0
    week = check([trade(1, 500, hour=16, minutes=60 * 30, stop=50)], target=3000, max_loss=EOD, weekend={"ok": False})
    assert state(week, "weekend").state == "held"


def test_position_size_counts_all_open_contracts_and_micros_as_tenths():
    lots = {"amount": "2", "micro": 10}
    assert state(check([trade(1, 100, qty=20)], target=3000, max_loss=EOD, lots=lots), "lots").state == "held"
    over = check([trade(1, 100, qty=21)], target=3000, max_loss=EOD, lots=lots)
    assert state(over, "lots").state == "broken" and "2.1 minis" in state(over, "lots").detail and over.pnl == 0
    together = [trade(1, 100, qty=15), trade(1, 100, qty=1, symbol="NQH2027")]
    assert state(check(together, target=3000, max_loss=EOD, lots=lots), "lots").state == "broken"
    doubled = check([trade(1, 100, qty=11)], target=3000, max_loss=EOD, lots=lots, scale=D(2))
    assert state(doubled, "lots").state == "broken"  # scaled up, eleven micros are twenty-two


def test_only_what_the_firm_offers_counts():
    trades = [trade(1, 500, stop=50), trade(1, 500, symbol="BTCUSD", hour=18, stop=50)]
    report = check(trades, target=3000, max_loss=EOD, markets=("futures",))
    assert state(report, "market").state == "broken" and "BTCUSD" in state(report, "market").detail
    assert report.pnl == 500


def test_news_uses_the_official_dates_and_still_asks():
    # The jobs report of 4 December came out at 08:30 New York, 15:30 Sofia.
    rule = {"ok": False, "minutes": 2}
    on = [[Fill("MNQH2027", "buy", D(1), D(25000), datetime(2026, 12, 4, 15, 29)),
           Fill("MNQH2027", "sell", D(1), D(25100), datetime(2026, 12, 4, 15, 50))]]
    hit = state(check(on, target=3000, max_loss=EOD, news=rule), "news")
    assert hit.state == "broken" and "US jobs report" in hit.detail
    assert state(check([trade(3, 100)], target=3000, max_loss=EOD, news=rule), "news").state == "ask"


def test_a_missing_opening_time_is_asked_not_assumed():
    pair = trade(1, 500, stop=50, flags=["time_unknown"])
    report = check([pair], target=3000, max_loss=EOD, overnight={"ok": False}, hold_time={"n": 60})
    assert state(report, "overnight").state == "ask" and state(report, "hold_time").state == "ask"


def test_short_trades_open_losses_and_risk():
    quick = check([trade(1, 500, minutes=0, stop=50)], target=3000, max_loss=EOD, hold_time={"n": 60})
    assert state(quick, "hold_time").state == "broken" and quick.pnl == 0
    deep = check([trade(1, -900)], target=3000, max_loss=EOD, open_loss={"amount": "500"})
    assert state(deep, "open_loss").state == "broken"
    assert state(check([trade(1, 90, stop=400)], target=3000, max_loss=EOD, open_loss={"amount": "500"}), "open_loss").state == "held"
    assert state(check([trade(1, 90, stop=900)], target=3000, max_loss=EOD, trade_risk={"amount": "750"}), "trade_risk").state == "broken"


# ---------------------------------------------------------------------------
# Bounds of what is counted
# ---------------------------------------------------------------------------

def test_only_trades_opened_since_the_start_count():
    trades = [trade(1, 5000), trade(3, 200)]
    report = check(trades, started=date(2026, 12, 2), target=3000, max_loss=EOD)
    assert report.pnl == 200 and report.trades == 1


def test_scaling_moves_every_amount():
    report = check([trade(1, 1000)], target=3000, max_loss=EOD, scale=D("0.5"))
    assert report.pnl == 500


def test_incomplete_records_are_a_question():
    report = check([trade(1, 3100, stop=50)], target=3000, max_loss=EOD, gaps=["Week 3 does not add up"])
    assert report.verdict == "met" and "Week 3" in state(report, "records").detail


def test_casual_mode_asks_nothing():
    rules_ = rulebook.casual_rules(D(50000), D(4), D(10), D(2), 2, None)
    fills = [f for pair in (trade(1, 1500), trade(2, -1200), trade(3, 1800)) for f in pair]
    report = run(ledger(fills, [], SOFIA), rules_, CHART, D(50000), date(2026, 12, 1), simple=True, gaps=["Week 1"])
    assert report.verdict == "passed" and not report.asks and not report.opens
    assert report.pnl == 2100 and state(report, "daily_loss").state == "held"


def test_no_trades_at_all():
    report = check([], target=3000, max_loss=EOD, min_days={"n": 2}, today=date(2026, 12, 2), inactivity={"n": 7})
    assert report.verdict == "running" and report.progress == 0 and report.room == 2000
    assert "first trade" in state(report, "inactivity").detail


def test_every_stage_of_every_firm_can_be_checked():
    fills = [f for d in range(1, 12) for f in trade(d, 200 if d % 3 else -350, stop=300)]
    fills += trade(3, 120, symbol="BTCUSD", hour=20) + trade(4, 90, symbol="EURUSD", qty=1000, hour=21)
    book = ledger(fills, [], SOFIA)
    count = 0
    for firm in rulebook.firms().values():
        for program in firm.programs:
            size = program.size_near(D(50000))
            for stage in program.stages:
                report = run(book, rulebook.rules_for(firm, program, stage, size), program.clock, size.size,
                             date(2026, 11, 30), markets=firm.markets, today=date(2026, 12, 12))
                count += 1
                assert report.verdict in ("running", "failed", "met", "passed")
                for one in report.checks:
                    assert one.state in challenge.STATES and one.name and "None" not in one.detail, (firm.id, one)
                    if one.state == "ask":
                        assert one.ask and one.detail
    assert count > 200
