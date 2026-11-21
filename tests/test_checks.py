"""The four arithmetic cross-checks, on rows read from the recorded fixtures."""
from __future__ import annotations

import copy
from datetime import date, datetime
from decimal import Decimal

from app import checks, extraction, scoring
from app.services import Fill
from tests import sample
from tests.conftest import WEEK_END, WEEK_START, compare, load_pass

D = Decimal
MONDAY = date(2026, 11, 9)


def fills_from(rows) -> list[Fill]:
    """Filled orders as plain fills, using only values both passes agreed on."""
    return [
        Fill(
            symbol=row.accepted("symbol"), side=row.accepted("side"), qty=row.accepted("qty"),
            fill_price=row.accepted("fill_price"), commission=row.accepted("commission"),
            pnl=row.accepted("pnl"), closing_time=datetime.fromisoformat(row.accepted("closing_time")),
        )
        for row in rows if row.accepted("status") == "filled"
    ]


def reading(orders, **changes) -> dict:
    data = sample.history_reading(orders, MONDAY)
    for row in data["rows"]:
        for name, value in changes.items():
            row[name] = value
            row["confidence"][name] = 1.0
    return data


def rows_of(data: dict):
    return extraction.compare_passes(data, copy.deepcopy(data)).rows


# -- check 1: P&L column vs arithmetic --------------------------------------

def test_check1_long_and_short_trades_match_their_pnl_column():
    long_trade = checks.check_trade_pnl(D("228.40"), D("232.10"), D("100"), 1, D("1.00"), D("369.00"))
    assert long_trade.ok and long_trade.expected == D("369.00")
    short_trade = checks.check_trade_pnl(D("348.00"), D("341.20"), D("50"), -1, D("1.00"), D("339.00"))
    assert short_trade.ok and short_trade.expected == D("339.00")


def test_check1_tolerance_is_one_percent():
    assert checks.check_trade_pnl(D("228.40"), D("232.10"), D("100"), 1, D("1.00"), D("366.00")).ok  # 0.8% off
    assert not checks.check_trade_pnl(D("228.40"), D("232.10"), D("100"), 1, D("1.00"), D("364.00")).ok  # 1.4% off


def test_check1_catches_a_quantity_both_passes_misread():
    result = compare("history_pnl")  # MSFT sell read as 60 by both passes; really 80
    msft_sell = result.rows[2]
    assert msft_sell.accepted("qty") == D("60")  # agreement alone cannot see the error
    fills = fills_from(result.rows)
    closures = scoring.pair_fifo(fills)
    verdicts = {}
    for index, closure in closures.items():
        fill = fills[index]
        check = checks.check_trade_pnl(
            closure.entry_price, fill.fill_price, closure.closed_qty, closure.direction, fill.commission, fill.pnl
        )
        verdicts[fill.symbol] = check
    assert verdicts["AAPL"].ok and verdicts["TSLA"].ok
    assert not verdicts["MSFT"].ok
    assert verdicts["MSFT"].expected == D("-346.00") and verdicts["MSFT"].shown == D("-461.00")


# -- check 2: reconciliation -------------------------------------------------

def test_check2_the_sample_week_reconciles(unique_rows):
    stats = scoring.week_stats(fills_from(unique_rows), WEEK_START, WEEK_END)
    assert stats.closed_pnl == D("247.00")
    assert stats.opening_commission == D("3.00")
    result = checks.reconcile(stats.closed_pnl, D("100000.00"), D("100244.00"), stats.opening_commission)
    assert result.ok and result.gap == 0


def test_check2_catches_a_misread_digit_that_both_passes_agreed_on():
    misread = compare("history_1_misread")  # AAPL sell read as 282.10 twice; really 232.10
    aapl_sell = misread.rows[0]
    assert aapl_sell.accepted("fill_price") == D("282.10")
    assert not aapl_sell.flagged  # two-pass agreement is blind to this error
    second = load_pass("history_2.pass1.json")
    rows, _ = checks.dedupe_rows(misread.rows + extraction.compare_passes(second, second).rows)
    stats = scoring.week_stats(fills_from(rows), WEEK_START, WEEK_END)
    result = checks.reconcile(stats.closed_pnl, D("100000.00"), D("100244.00"), stats.opening_commission)
    assert not result.ok
    assert result.gap == D("-5000.00")  # (282.10 - 232.10) x 100 shares of P&L that never happened
    assert result.as_dict()["ok"] is False


def test_check2_tolerance_is_two_percent():
    assert checks.reconcile(D("500"), D("100000"), D("100509")).ok  # gap 9 of 509: 1.8%
    assert not checks.reconcile(D("500"), D("100000"), D("100511")).ok  # gap 11 of 511: 2.2%


def test_check2_names_the_unexplained_amount():
    assert checks.reconcile(D("0"), D("100000"), D("100000")).ok
    unexplained = checks.reconcile(D("0"), D("100000"), D("100012.40"))
    assert not unexplained.ok and unexplained.gap == D("12.40")


# -- check 3: sanity bounds --------------------------------------------------

def sane(**overrides) -> dict:
    values = dict(
        side="buy", qty=D("10"), prices={"fill_price": D("100")},
        closing_time=datetime(2026, 11, 11, 12, 0), week_start=WEEK_START, week_end=WEEK_END,
    )
    values.update(overrides)
    return checks.sanity_violations(**values)


def test_check3_a_sane_row_has_no_violations():
    assert sane() == {}
    assert sane(closing_time=datetime(2026, 11, 9, 0, 0, 0)) == {}  # Monday, first second
    assert sane(closing_time=datetime(2026, 11, 15, 23, 59, 59)) == {}  # Sunday, last second


def test_check3_each_bound_flags_its_own_field():
    assert list(sane(qty=D("0"))) == ["qty"]
    assert list(sane(qty=D("-5"))) == ["qty"]
    assert list(sane(prices={"fill_price": D("0")})) == ["fill_price"]
    assert list(sane(prices={"fill_price": D("-1.5")})) == ["fill_price"]
    assert list(sane(side="hold")) == ["side"]
    assert list(sane(closing_time=datetime(2026, 11, 8, 23, 59, 59))) == ["closing_time"]  # Sunday before
    assert list(sane(closing_time=datetime(2026, 11, 16, 0, 0, 0))) == ["closing_time"]  # Monday after
    assert set(sane(side="", qty=None, prices={"fill_price": None}, closing_time=None)) == {
        "side", "qty", "fill_price", "closing_time"
    }


# -- check 4: duplicates across captures ------------------------------------

def test_check4_overlapping_scroll_screenshots_never_double_count(overlapping_rows):
    assert len(overlapping_rows) == 9  # 5 rows in the first screenshot + 4 in the second
    unique, merged = checks.dedupe_rows(overlapping_rows)
    assert merged == 2
    assert [row.accepted("order_id") for row in unique] == [o.order_id for o in sample.DAVID_ORDERS]
    shared = next(row for row in unique if row.accepted("order_id") == "2001234549")
    assert shared.capture_ids == [1, 2]  # seen in both captures, counted once
    assert len(fills_from(unique)) == 6


def test_check4_same_fill_within_60_seconds_is_one_trade_without_an_order_id():
    order = sample.DAVID_ORDERS[0]
    first = rows_of(reading([order], order_id=None))
    close = rows_of(reading([order], order_id=None, closing_time="2026-11-12 15:31:10"))  # 58s later
    far = rows_of(reading([order], order_id=None, closing_time="2026-11-12 15:31:13"))  # 61s later
    assert checks.dedupe_rows(first + close)[1] == 1
    assert checks.dedupe_rows(first + far)[1] == 0


def test_check4_different_order_ids_are_two_trades_even_if_identical_otherwise():
    order = sample.DAVID_ORDERS[0]
    twin = rows_of(reading([order], order_id="2001234577"))
    unique, merged = checks.dedupe_rows(rows_of(reading([order])) + twin)
    assert merged == 0 and len(unique) == 2


def test_check4_conflicting_copies_are_flagged_never_resolved():
    order = sample.DAVID_ORDERS[0]
    unique, merged = checks.dedupe_rows(rows_of(reading([order])) + rows_of(reading([order], qty="160")))
    assert merged == 1
    qty = unique[0].fields["qty"]
    assert qty.flagged and qty.reason == "duplicate_conflict" and qty.value is None
    assert qty.candidates == [D("100"), D("160")]


def test_check4_a_clean_copy_settles_a_cell_cut_off_in_the_other_capture():
    order = sample.DAVID_ORDERS[0]
    cut = reading([order])
    cut["rows"][0]["fill_price"] = None
    cut["rows"][0]["confidence"]["fill_price"] = 0.0  # cut off by the screen edge
    cut_rows = rows_of(cut)
    assert cut_rows[0].fields["fill_price"].flagged
    unique, merged = checks.dedupe_rows(cut_rows + rows_of(reading([order])))
    assert merged == 1
    assert unique[0].accepted("fill_price") == D("232.10")


def test_check4_a_capture_that_shows_the_stop_column_fills_it_in_for_one_that_does_not():
    entry = next(o for o in sample.DAVID_ORDERS if o.order_id == "2001234549")  # TSLA, stop 352.00
    without = rows_of(reading([entry]))
    shown = sample.history_reading([entry], MONDAY, headers=sample.BRACKET_HEADERS)
    unique, merged = checks.dedupe_rows(without + rows_of(shown))
    assert merged == 1
    assert unique[0].fields["stop_loss"].value == D("352.00") and not unique[0].fields["stop_loss"].flagged
    assert unique[0].accepted("take_profit") == D("341.20")
