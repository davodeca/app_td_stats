"""The confirmation step: draft from stored extractions, then the rules for saving.

These use in-memory ORM objects only. No database is needed to prove that a
flagged cell cannot be saved unconfirmed and that provenance is recorded.
"""
from __future__ import annotations

import copy
from decimal import Decimal

import pytest

from app import services
from app.models import Capture, Extraction, Player, Submission, Week
from tests.conftest import WEEK_END, WEEK_START, load_pass

D = Decimal
WEEK = Week(id=1, season_id=1, week_start=WEEK_START, week_end=WEEK_END)


def make_submission(end_equity: str = "100244.00", stems=("history_1", "history_2", "account_summary")) -> Submission:
    submission = Submission(id=1, player_id=1, week_id=1, end_equity=D(end_equity), notes="")
    submission.player = Player(id=1, name="David", accent_color="p1", start_equity=D("100000"))
    submission.week = Week(id=1, season_id=1, week_start=WEEK_START, week_end=WEEK_END)
    for number, stem in enumerate(stems, 1):
        capture = Capture(id=number, kind="image", stored_path=f"sub1/{stem}.png", sha256=stem, frame_index=None)
        capture.extractions = [
            Extraction(pass_no=1, raw_json=load_pass(f"{stem}.pass1.json"), model="fixture"),
            Extraction(pass_no=2, raw_json=load_pass(f"{stem}.pass2.json"), model="fixture"),
        ]
        submission.captures.append(capture)
    return submission


@pytest.fixture
def submission() -> Submission:
    return make_submission()


@pytest.fixture
def draft(submission):
    return services.build_draft(submission, submission.week)


def initial_form(draft, submission) -> dict:
    """What a browser would post if the player changed nothing."""
    view = services.build_confirm_view(draft, submission)
    form = {cell.name: cell.value for row in view.rows for cell in row.cells}
    form["end_equity"] = view.equity.value
    return form


def resolved_form(draft, submission) -> dict:
    """The player fixes the disagreement and confirms the low-confidence cell."""
    form = initial_form(draft, submission)
    form.update({"r2.fill_price": "415.25", "r2.fill_price.ok": "1", "r0.qty.ok": "1"})
    return form


def test_draft_merges_captures_into_one_row_per_order(draft):
    assert [row.value("symbol") for row in draft.rows] == ["AAPL", "TSLA", "MSFT", "TSLA", "MSFT", "AAPL"]
    assert draft.duplicates_merged == 2  # the two rows the scroll screenshots share
    assert [row.value("symbol") for row in draft.excluded] == ["NVDA"]  # cancelled order, not a trade
    assert draft.rows[3].capture_ids == [1, 2]
    assert draft.unread == 0
    assert draft.fields == ["symbol", "side", "order_type", "qty", "fill_price", "commission", "closing_time", "order_id"]


def test_draft_reads_equity_from_the_account_summary_capture(draft):
    assert draft.equity.value == D("100244.00")
    assert services.equity_status(draft, D("100244.00"))[0] == "verified"
    status, message = services.equity_status(draft, D("100242.00"))
    assert status == "differs" and "100,244.00" in message and "100,242.00" in message


def test_view_marks_exactly_the_uncertain_cells(draft, submission):
    view = services.build_confirm_view(draft, submission)
    flagged = [cell.name for row in view.rows for cell in row.cells if cell.flagged]
    assert flagged == ["r0.qty", "r2.fill_price"]
    assert view.flagged_total == 2
    by_name = {cell.name: cell for row in view.rows for cell in row.cells}
    assert by_name["r0.qty"].value == "100"  # agreed reading offered for confirmation
    assert by_name["r0.qty"].candidates == []  # nothing to choose between
    assert by_name["r2.fill_price"].value == ""  # disagreement: nothing is pre-filled
    assert by_name["r2.fill_price"].candidates == ["415.25", "415.26"]
    assert by_name["r2.fill_price"].numeric


def test_nothing_is_saved_while_a_flagged_cell_is_unconfirmed(draft, submission):
    parsed = services.parse_confirmation(draft, initial_form(draft, submission), submission.week)
    assert parsed.errors["r0.qty"] == "Confirm or correct this cell."
    assert "r2.fill_price" in parsed.errors

    # Typing a value is not enough on the server: the confirmation marker must be there.
    form = initial_form(draft, submission)
    form["r2.fill_price"] = "415.25"
    form["r0.qty.ok"] = "1"
    assert list(services.parse_confirmation(draft, form, submission.week).errors) == ["r2.fill_price"]


def test_confirmed_rows_record_where_every_value_came_from(draft, submission):
    parsed = services.parse_confirmation(draft, resolved_form(draft, submission), submission.week)
    assert parsed.errors == {}
    assert len(parsed.rows) == 6
    assert parsed.end_equity == D("100244.00")
    aapl_sell, msft_sell = parsed.rows[0], parsed.rows[2]
    assert aapl_sell.sources["qty"] == "confirmed"  # uncertain reading, confirmed unchanged
    assert msft_sell.sources["fill_price"] == "human"  # the passes disagreed; the player chose
    assert msft_sell.values["fill_price"] == D("415.25")
    assert all(source == "model" for name, source in aapl_sell.sources.items() if name != "qty")
    assert set(parsed.rows[1].sources.values()) == {"model"}
    assert msft_sell.capture_id == 1


def test_editing_an_agreed_cell_is_recorded_as_hand_entered(draft, submission):
    form = resolved_form(draft, submission)
    form["r1.qty"] = "55"
    parsed = services.parse_confirmation(draft, form, submission.week)
    assert parsed.errors == {}
    assert parsed.rows[1].values["qty"] == D("55") and parsed.rows[1].sources["qty"] == "human"


def test_rows_can_be_deleted_and_added_by_hand(draft, submission):
    form = resolved_form(draft, submission)
    form["r5.delete"] = "1"
    form.update({
        "n0.symbol": "nvda", "n0.side": "Buy", "n0.order_type": "market", "n0.qty": "20",
        "n0.fill_price": "1,145.50", "n0.commission": "", "n0.closing_time": "2026-11-13 10:00:00",
        "n0.order_id": "",
        "n1.symbol": "", "n1.qty": "",  # an untouched blank row is ignored
    })
    parsed = services.parse_confirmation(draft, form, submission.week)
    assert parsed.errors == {}
    assert [row.key for row in parsed.rows] == ["r0", "r1", "r2", "r3", "r4", "n0"]
    added = parsed.rows[-1]
    assert added.values["symbol"] == "NVDA" and added.values["fill_price"] == D("1145.50")
    assert added.values["commission"] is None and added.capture_id is None and added.confidence is None
    assert set(added.sources.values()) == {"human"}


def test_sanity_bounds_and_bad_input_block_saving_with_a_reason(draft, submission):
    form = resolved_form(draft, submission)
    form["r1.closing_time"] = "2026-11-17 14:02:44"  # the week after
    form["r3.qty"] = "0"
    form["r4.fill_price"] = "4x1.00"
    form["r5.side"] = "hold"
    errors = services.parse_confirmation(draft, form, submission.week).errors
    assert "outside the submitted week" in errors["r1.closing_time"]
    assert errors["r3.qty"] == "Quantity must be greater than 0."
    assert errors["r4.fill_price"] == "Enter a number like 1234.50."
    assert errors["r5.side"] == "Side must be buy or sell."


def test_end_equity_that_contradicts_the_capture_must_be_confirmed():
    submission = make_submission(end_equity="100242.00")  # an earlier day's figure, or a typo
    draft = services.build_draft(submission, submission.week)
    view = services.build_confirm_view(draft, submission)
    assert view.equity.value == "100244.00" and view.equity_status == "verified"  # the field starts from the picture
    form = resolved_form(draft, submission)
    form["end_equity"] = "100242.00"  # typed over it: the picture says 100,244.00
    view = services.build_confirm_view(draft, submission, form)
    assert view.equity.flagged and view.equity_status == "differs"
    assert view.flagged_total == 3
    assert view.to_check[-1]["where"] == "Equity now"
    assert "end_equity" in services.parse_confirmation(draft, form, submission.week).errors
    form["end_equity.ok"] = "1"
    assert services.parse_confirmation(draft, form, submission.week).errors == {}
    form["end_equity"] = "100244.00"  # corrected to match the capture
    del form["end_equity.ok"]
    assert services.parse_confirmation(draft, form, submission.week).errors == {}


def test_missing_account_summary_is_stated_not_hidden():
    submission = make_submission(stems=("history_1", "history_2"))
    draft = services.build_draft(submission, submission.week)
    assert draft.equity is None
    status, message = services.equity_status(draft, D("100244.00"))
    assert status == "unverified" and "No picture shows your equity" in message


def test_cut_off_edges_are_reported_only_where_no_capture_overlaps(draft):
    # history_1 is cut off at the bottom and history_2 at the top, but they share
    # two rows, so nothing can have been lost between them.
    assert not any("reaches the" in note for note in draft.notes)

    alone = make_submission(stems=("history_1", "account_summary"))
    notes = services.build_draft(alone, alone.week).notes
    assert any("reaches the bottom edge" in note and "add a screenshot that overlaps" in note for note in notes)


def test_stored_equity_is_shown_the_way_it_was_typed(draft, submission):
    submission.end_equity = D("100244.0000")  # as it comes back from a NUMERIC(20, 4) column
    assert services.build_confirm_view(draft, submission).equity.value == "100244.00"
    assert services.format_money(D("0.1250")) == "0.125"


def test_capture_missing_a_pass_blocks_the_draft():
    submission = make_submission()
    submission.captures[1].extractions.pop()  # the second pass never completed
    draft = services.build_draft(submission, submission.week)
    assert draft.unread == 1
    assert any("not been read yet" in note for note in draft.notes)


def test_agreed_value_that_fails_a_sanity_check_is_flagged_in_the_draft():
    submission = make_submission()
    submission.week = Week(id=2, season_id=1, week_start=WEEK_START.replace(day=16), week_end=WEEK_END.replace(day=22))
    draft = services.build_draft(submission, submission.week)  # captures are from the week before
    assert all(row.fields["closing_time"].reason == "out_of_bounds" for row in draft.rows)


def with_bracket_columns(submission: Submission, stops: dict) -> Submission:
    """Give the History captures Take Profit and Stop Loss columns, levels keyed by order id."""
    for capture in submission.captures:
        for extraction in capture.extractions:
            data = copy.deepcopy(extraction.raw_json)
            if data["screen_type"] == "order_history":
                data["headers_seen"] += ["Take Profit", "Stop Loss"]
                for row in data["rows"]:
                    take_profit, stop_loss = stops.get(row["order_id"], (None, None))
                    row.update(take_profit=take_profit, stop_loss=stop_loss)
                    row["confidence"].update(take_profit=1.0 if take_profit is None else 0.99,
                                             stop_loss=1.0 if stop_loss is None else 0.99)
            extraction.raw_json = data
    return submission


def test_stop_and_target_columns_are_shown_only_when_captured_and_then_stored():
    plain = services.build_draft(make_submission(), WEEK)
    assert "stop_loss" not in plain.fields and "placing_time" not in plain.fields
    submission = with_bracket_columns(make_submission(), {"2001234533": ("234.00", "226.00")})
    draft = services.build_draft(submission, submission.week)
    assert draft.fields == ["symbol", "side", "order_type", "qty", "fill_price", "take_profit", "stop_loss",
                            "commission", "closing_time", "order_id"]
    parsed = services.parse_confirmation(draft, resolved_form(draft, submission), submission.week)
    assert parsed.errors == {}
    aapl_buy = next(row for row in parsed.rows if row.values["order_id"] == "2001234533")
    assert (aapl_buy.values["stop_loss"], aapl_buy.values["take_profit"]) == (D("226.00"), D("234.00"))
    assert aapl_buy.sources["stop_loss"] == "model" and aapl_buy.values["placing_time"] is None
    assert all(row.values["stop_loss"] is None for row in parsed.rows if row is not aapl_buy)


def test_orders_that_were_not_filled_are_kept_with_agreed_values_only():
    submission = make_submission()
    draft = services.build_draft(submission, submission.week)
    parsed = services.parse_confirmation(draft, resolved_form(draft, submission), submission.week)
    (nvda,) = services.unfilled_orders(submission, draft, parsed)
    assert (nvda.symbol, nvda.side, nvda.order_type, nvda.status) == ("NVDA", "buy", "limit", "cancelled")
    assert nvda.qty == D("20") and nvda.closing_time.isoformat() == "2026-11-11T11:20:00"
    assert (nvda.player_id, nvda.week_id, nvda.capture_id) == (1, 1, 1)


def test_a_row_the_player_marks_as_not_filled_is_kept_as_an_unfilled_order():
    submission = make_submission()
    for capture in submission.captures[:1]:
        data = copy.deepcopy(capture.extractions[1].raw_json)
        data["rows"][1]["status"] = "Cancelled"  # TSLA buy: the two readings disagree on the status
        capture.extractions[1].raw_json = data
    draft = services.build_draft(submission, submission.week)
    assert draft.show_status
    form = resolved_form(draft, submission)
    form.update({"r1.status": "cancelled", "r1.status.ok": "1"})
    parsed = services.parse_confirmation(draft, form, submission.week)
    assert parsed.errors == {} and parsed.not_filled == [1]
    assert [o.symbol for o in services.unfilled_orders(submission, draft, parsed)] == ["NVDA", "TSLA"]


def test_a_balance_history_capture_is_named_and_nothing_is_read_from_it():
    submission = make_submission(stems=("history_1", "history_2"))
    balance = {
        "screen_type": "balance_history", "headers_seen": ["Time", "Balance Before", "Balance After", "Realized P&L"],
        "cut_off_top": False, "cut_off_bottom": False,
        # Even if the model put rows in, a Balance History has no orders to confirm.
        "rows": load_pass("history_2.pass1.json")["rows"][:1],
        "account": {"balance": None, "equity": None, "confidence": {"balance": 1.0, "equity": 1.0}},
    }
    capture = Capture(id=9, kind="image", stored_path="sub1/balance.png", sha256="balance", frame_index=None)
    capture.extractions = [Extraction(pass_no=1, raw_json=balance, model="fixture"),
                           Extraction(pass_no=2, raw_json=balance, model="fixture")]
    submission.captures.append(capture)
    draft = services.build_draft(submission, submission.week)
    assert len(draft.rows) == 6  # the History captures, nothing more
    assert any(note.startswith("Capture 3 is the Balance History tab, but no closed position shows in it")
               for note in draft.notes)
