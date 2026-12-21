"""Normalisation and the two-pass agreement check, against recorded pass fixtures."""
from __future__ import annotations

import copy
from decimal import Decimal

import pytest

from app import extraction
from app.extraction import AGREED, NEEDS_REVIEW, Unparseable, compare_field, compare_passes, normalise, parse_number
from tests.conftest import compare, load_pass


def filled(result):
    return [row for row in result.rows if row.value("status") == "filled"]


# -- normalisation ----------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("1,234.50", "1234.50"),
    ("100 000.00", "100000.00"),
    ("100 000.00", "100000.00"),
    ("−461.00", "-461.00"),
    ("+369.00", "369.00"),
    ("$1,234.50", "1234.50"),
    ("12.40 USD", "12.40"),
    ("232.10", "232.10"),
])
def test_numbers_are_parsed_without_changing_a_digit(raw, expected):
    assert str(parse_number(raw)) == expected


@pytest.mark.parametrize("raw", ["", "  ", "-", "—", None, "N/A"])
def test_empty_cells_are_none(raw):
    assert parse_number(raw) is None


@pytest.mark.parametrize("raw", ["1,5", "12,34.5", "1.234,56", "abc", "(12.40)", "12.4.0", "1 23"])
def test_ambiguous_numbers_are_refused_not_guessed(raw):
    with pytest.raises(Unparseable):
        parse_number(raw)


def test_times_and_text_fields():
    assert normalise("closing_time", "2026-11-12 15:30:12") == "2026-11-12T15:30:12"
    assert normalise("closing_time", "12 Nov 2026 15:30") == "2026-11-12T15:30:00"
    assert normalise("side", "  Sell ") == "sell"
    assert normalise("symbol", "nasdaq:aapl") == "NASDAQ:AAPL"
    assert normalise("order_id", " 2001234576 ") == "2001234576"
    with pytest.raises(Unparseable):
        normalise("closing_time", "yesterday afternoon")


# -- two-pass comparison ----------------------------------------------------

def test_agreement_is_accepted():
    result = compare("history_2")  # both passes returned the same reading
    assert result.screen_type == "order_history"
    assert len(result.rows) == 4
    rows = filled(result)
    assert len(rows) == 3
    assert not any(row.flagged for row in rows)
    tsla = rows[0]
    assert tsla.accepted("symbol") == "TSLA"
    assert tsla.accepted("side") == "sell"
    assert tsla.accepted("qty") == Decimal("50")
    assert tsla.accepted("fill_price") == Decimal("348.00")
    assert tsla.accepted("closing_time") == "2026-11-10T10:15:30"
    assert all(f.status == AGREED for f in tsla.fields.values())


def test_disagreement_is_flagged_and_no_winner_is_picked():
    fill = compare("history_1").rows[2].fields["fill_price"]  # pass 1: 415.25, pass 2: 415.26
    assert fill.status == NEEDS_REVIEW
    assert fill.reason == "disagree"
    assert fill.value is None  # never auto-picked, never averaged
    assert fill.candidates == [Decimal("415.25"), Decimal("415.26")]


def test_low_confidence_is_flagged_even_when_both_passes_agree():
    qty = compare("history_1").rows[0].fields["qty"]  # same digits, pass 2 confidence 0.62
    assert qty.status == NEEDS_REVIEW
    assert qty.reason == "low_confidence"
    assert qty.value == Decimal("100")  # offered to the player, who must confirm it
    assert qty.confidence == pytest.approx(0.62)


def test_only_the_doubtful_cells_are_flagged():
    flagged = [
        (row.value("symbol"), name)
        for row in filled(compare("history_1")) for name, f in row.fields.items() if f.flagged
    ]
    assert flagged == [("AAPL", "qty"), ("MSFT", "fill_price")]


def test_confidence_floor_is_point_nine():
    assert compare_field("qty", "10", 0.90, "10", 0.95).status == AGREED
    assert compare_field("qty", "10", 0.89, "10", 0.99).status == NEEDS_REVIEW


def test_comparison_is_numeric_after_normalisation():
    assert compare_field("qty", "10", 1.0, "10.0", 1.0).status == AGREED
    assert compare_field("fill_price", "1,234.50", 1.0, "1234.5", 1.0).status == AGREED


def test_unreadable_and_empty_cells():
    unreadable = compare_field("qty", None, 0.0, None, 0.0)  # cut off: null, confidence 0
    assert unreadable.flagged and unreadable.value is None
    empty = compare_field("commission", None, 1.0, "", 1.0)  # visibly empty: null, confident
    assert empty.status == AGREED and empty.value is None
    garbled = compare_field("qty", "1O0", 0.95, "100", 0.95)  # letter O: not a number
    assert garbled.flagged and garbled.reason == "unreadable" and garbled.value is None


def test_a_row_seen_by_only_one_pass_is_flagged_entirely():
    one = load_pass("history_2.pass1.json")
    two = copy.deepcopy(one)
    two["rows"].pop()
    result = compare_passes(one, two)
    assert len(result.rows) == 4
    lone = result.rows[-1].fields
    assert all(f.reason == "unpaired_row" for name, f in lone.items() if name not in extraction.OPTIONAL_COLUMNS)
    # Columns this capture does not show (stop loss, take profit...) have nothing to confirm.
    assert not any(lone[name].flagged for name in extraction.OPTIONAL_COLUMNS)
    assert any("different number of rows" in note for note in result.notes)


def test_a_stored_reading_from_before_the_stop_columns_is_not_flagged_for_them():
    # The committed fixtures are older readings: their rows have no stop_loss key at all.
    one = load_pass("history_2.pass1.json")
    assert "stop_loss" not in one["rows"][0]
    for row in compare_passes(one, copy.deepcopy(one)).rows:
        for name in ("stop_price", "take_profit", "stop_loss", "placing_time"):
            assert row.fields[name].status == AGREED and row.fields[name].value is None


def test_stop_take_profit_and_placing_time_are_read_from_their_own_columns():
    one = load_pass("history_2.pass1.json")
    one["headers_seen"] += ["Stop Price", "Take Profit", "Stop Loss", "Placing Time"]
    for row in one["rows"]:
        for name in ("stop_price", "take_profit", "stop_loss", "placing_time"):
            row[name] = None
            row["confidence"][name] = 1.0
    entry = one["rows"][-1]
    entry.update(stop_loss="226.00", take_profit="1,234.00", placing_time="2026-11-09 14:30:55")
    entry["confidence"].update(stop_loss=0.99, take_profit=0.99, placing_time=0.99)
    row = compare_passes(one, copy.deepcopy(one)).rows[-1]
    assert row.accepted("stop_loss") == Decimal("226.00")
    assert row.accepted("take_profit") == Decimal("1234.00")
    assert row.accepted("placing_time") == "2026-11-09T14:30:55"
    assert extraction.fields_backed_by_headers(["Stop Price", "Take Profit", "Stop Loss", "Placing Time"]) == {
        "stop_price", "take_profit", "stop_loss", "placing_time",
    }
    # Without the printed header, a stop-loss reading is not trusted.
    one["headers_seen"].remove("Stop Loss")
    assert compare_passes(one, copy.deepcopy(one)).rows[-1].fields["stop_loss"].reason == "header_unverified"
    # "Profit" alone is still the P&L column, and "Placing Time" is not the closing time.
    assert extraction.fields_backed_by_headers(["Profit", "Placing Time"]) == {"pnl", "placing_time"}


def test_rows_are_paired_by_order_id_not_by_position():
    one = load_pass("history_2.pass1.json")
    two = copy.deepcopy(one)
    two["rows"].reverse()
    assert not any(row.flagged for row in filled(compare_passes(one, two)))


def test_a_value_is_not_trusted_without_its_column_header():
    reading = load_pass("history_2.pass1.json")
    reading["headers_seen"].remove("Fill Price")
    rows = filled(compare_passes(reading, reading))
    assert all(row.fields["fill_price"].reason == "header_unverified" for row in rows)
    assert not any(row.fields["qty"].flagged for row in rows)

    reading["headers_seen"] = []
    result = compare_passes(reading, reading)
    # The symbol is the exception: a phone's order card prints it at the top with no label.
    assert all(f.flagged for row in filled(result) for name, f in row.fields.items()
               if f.value is not None and name != "symbol")
    assert not any(row.fields["symbol"].flagged for row in filled(result))
    assert any("No column headers" in note for note in result.notes)


def test_cut_off_is_reported_if_either_pass_saw_it():
    assert compare("history_1").cut_off_bottom is True
    assert compare("history_2").cut_off_top is True


def test_account_summary_reading():
    result = compare("account_summary")
    assert result.screen_type == "account_summary"
    assert result.rows == []
    assert result.account["equity"].value == Decimal("100244.00")
    assert not result.account["equity"].flagged


def test_schema_and_instruction_carry_the_hard_rules():
    schema = extraction.response_schema()
    row = schema["properties"]["rows"]["items"]
    # Numbers travel as strings so no digit can be rounded on the way out of the model.
    assert all(row["properties"][name]["type"] == "STRING" for name in extraction.NUMERIC_FIELDS)
    assert set(row["properties"]["confidence"]["required"]) == set(extraction.FIELDS)
    assert {"headers_seen", "cut_off_top", "cut_off_bottom"} <= set(schema["required"])
    text = extraction.EXTRACTION_INSTRUCTION
    for phrase in ("EXACTLY", "Compute nothing", "Guessing is a failure", "headers_seen", "cut_off_top"):
        assert phrase in text
