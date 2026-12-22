"""What a friend's first daily upload from an iPhone taught (2026-12-21).

His TradingView phone app shows orders as cards (no column headers, empty labels left out),
a futures contract (Micro Nasdaq: 2 dollars a point), the Balance History, and his equity at
the top of every tab. A chart picture carries the planned stop and target. The figures here
are made up; the shapes are what the readers returned for his pictures.
"""
from __future__ import annotations

import copy
import re
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app import checks, extraction, instruments, scoring, services
from app.models import Capture, DayRecord, Extraction, Player, Submission, Week
from tests.test_daily import confirm, db, storage, upload  # noqa: F401 (pytest fixtures)
from tests.test_day_pages import site  # noqa: F401 (pytest fixture)

D = Decimal
SYMBOL = "CME_MINI:MNQH2027"
ALL_FIELDS = ("symbol", "side", "order_type", "qty", "limit_price", "stop_price", "fill_price", "take_profit",
              "stop_loss", "commission", "pnl", "status", "placing_time", "closing_time", "order_id")
CARD_LABELS = ["Side", "Type", "Quantity", "Limit Price", "Fill Price", "Status", "Commission",
               "Placing Time", "Closing Time", "Order ID", "Stop Price"]  # no "Symbol": it heads the card


def card(confidence_of_absent: float, **values) -> dict:
    """One order card. Labels a card does not print are null; the second reader gives them confidence 0."""
    row = {name: values.get(name) for name in ALL_FIELDS}
    row["confidence"] = {name: (1.0 if values.get(name) is not None else confidence_of_absent) for name in ALL_FIELDS}
    return row


TARGET = dict(symbol=SYMBOL, side="Sell", order_type="Limit", qty="4", limit_price="21,530.00", fill_price="21,530.25",
              commission="4", status="Filled", placing_time="2026-12-21 16:02:10", closing_time="2026-12-21 16:40:31",
              order_id="900002")
STOP = dict(symbol=SYMBOL, side="Sell", order_type="Stop", qty="4", stop_price="21,470.00", status="Cancelled",
            placing_time="2026-12-21 16:02:10", closing_time="2026-12-21 16:40:31", order_id="900001")
ENTRY = dict(symbol=SYMBOL, side="Buy", order_type="Limit", qty="4", limit_price="21,500.00", fill_price="21,500.00",
             commission="4", status="Filled", placing_time="2026-12-21 15:58:02", closing_time="2026-12-21 16:02:09",
             order_id="900000")
ACCOUNT = {"balance": "50,112.00", "equity": "50,112.00", "confidence": {"balance": 1.0, "equity": 1.0}}
NO_CHART = {"symbol": None, "timeframe": None, "positions": [], "confidence": {"symbol": 1.0, "timeframe": 1.0}}
CLOSE_TEXT = (f"Close long position for symbol {SYMBOL} at price 21530.25 for 4 units. Position AVG Price was "
              "21500.000000, currency: USD, rate: 1.000000, point value: 2.000000")


def orders_screen(rows: list[dict], *, cut_off_bottom: bool) -> dict:
    return {"screen_type": "order_history", "headers_seen": list(CARD_LABELS), "cut_off_top": False,
            "cut_off_bottom": cut_off_bottom, "rows": rows, "account": dict(ACCOUNT), "balance_rows": [],
            "chart": NO_CHART}


def balance_screen(action: str = CLOSE_TEXT, realized: str = "+240.00 USD") -> dict:
    entry = {"time": "2026-12-21 16:40:31", "balance_before": "49,880.00", "balance_after": "50,120.00",
             "realized_pnl": realized, "action": action,
             "confidence": {k: 1.0 for k in ("time", "balance_before", "balance_after", "realized_pnl", "action")}}
    return {"screen_type": "balance_history", "headers_seen": ["Time", "Balance Before", "Balance After",
            "Realized PnL", "Action"], "cut_off_top": False, "cut_off_bottom": True, "rows": [],
            "account": dict(ACCOUNT), "balance_rows": [entry], "chart": NO_CHART}


def phone_upload(*screens: tuple[dict, dict]) -> Submission:
    submission = Submission(id=1, player_id=2, week_id=1, end_equity=None, notes="", latest_batch=1, confirmed_batch=0)
    submission.player = Player(id=2, name="Sam", accent_color="p2", start_equity=D("100000"))
    submission.week = Week(id=1, season_id=1, week_start=date(2026, 12, 21), week_end=date(2026, 12, 27))
    for number, (pass1, pass2) in enumerate(screens, 1):
        capture = Capture(id=number, kind="image", stored_path=f"s/{number}.png", sha256=str(number),
                          frame_index=None, batch=1)
        capture.extractions = [Extraction(pass_no=1, raw_json=pass1, model="m"),
                               Extraction(pass_no=2, raw_json=pass2, model="m")]
        submission.captures.append(capture)
    return submission


def his_upload() -> Submission:
    """Two overlapping card screenshots and the Balance History, as he sent them."""
    first = ([card(1.0, **TARGET), card(1.0, **STOP)], [card(0.0, **TARGET), card(0.0, **STOP)])
    second = ([card(1.0, **STOP), card(1.0, **ENTRY)], [card(0.0, **STOP), card(0.0, **ENTRY)])
    return phone_upload(
        (orders_screen(first[0], cut_off_bottom=True), orders_screen(first[1], cut_off_bottom=True)),
        (orders_screen(second[0], cut_off_bottom=True), orders_screen(second[1], cut_off_bottom=True)),
        (balance_screen(), balance_screen()),
    )


# --- instruments ----------------------------------------------------------------------------

@pytest.mark.parametrize("symbol, value", [
    (SYMBOL, "2"), ("MNQH2027", "2"), ("NQZ26", "20"), ("CME_MINI:ES1!", "50"), ("MESM6", "5"),
    ("NYMEX:CLF2027", "1000"), ("COMEX:MGCG2027", "10"), ("AAPL", "1"), ("BTCUSD", "1"), ("NQ", "1"), ("", "1"),
])
def test_point_value_by_contract(symbol, value):
    assert instruments.point_value(symbol) == D(value)


def test_a_futures_round_trip_is_worth_its_point_value():
    fills = [services.Fill(SYMBOL, "buy", D(4), D("21500.00"), D(4), None, datetime(2026, 12, 21, 16, 2)),
             services.Fill(SYMBOL, "sell", D(4), D("21530.25"), D(4), None, datetime(2026, 12, 21, 16, 40))]
    closure = scoring.pair_fifo(fills)[1]
    assert closure.gross == D("242.00")  # 30.25 points x 4 contracts x 2 dollars
    check = checks.check_trade_pnl(closure.entry_price, D("21530.25"), D(4), 1, D(4), D("238.00"), D(2))
    assert check.ok and check.expected == D("238.00")


def test_a_balance_history_entry_is_read_into_a_closed_position():
    position = instruments.closed_position(CLOSE_TEXT, D("240"), datetime(2026, 12, 21, 16, 40, 31))
    assert position.symbol == SYMBOL and position.direction == 1 and position.closing_side == "sell"
    assert (position.qty, position.exit_price, position.entry_price, position.point_value) == (
        D(4), D("21530.25"), D("21500.000000"), D("2.000000"))
    assert instruments.closed_position("Commission for: Close long position", D("-4"), datetime(2026, 12, 21)) is None


# --- the phone's order cards --------------------------------------------------------------------

def test_order_cards_read_cleanly_though_labels_are_missing_and_symbol_has_no_header():
    submission = his_upload()
    draft = services.build_draft(submission, submission.week)
    view = services.build_confirm_view(draft, submission)
    assert [(r.value("side"), r.value("order_type")) for r in draft.rows] == [("sell", "limit"), ("buy", "limit")]
    assert [r.value("status") for r in draft.excluded] == ["cancelled"]  # the stop leg, kept for the breakdown
    assert view.flagged_total == 0 and view.to_check == []


def test_equity_is_read_from_any_screen_that_prints_it():
    draft = services.build_draft(his_upload(), his_upload().week)
    assert draft.equity.value == D("50112.00") and not draft.equity.flagged
    view = services.build_confirm_view(draft, his_upload())
    assert view.equity.value == "50112.00" and view.equity_status == "verified"


def test_the_balance_history_gives_the_closing_order_its_pnl():
    draft = services.build_draft(his_upload(), his_upload().week)
    closing = next(r for r in draft.rows if r.value("side") == "sell")
    assert closing.value("pnl") == D("236.00")  # realised 240 less this order's 4 commission
    assert draft.closes_matched == 1
    assert not any("Balance History" in note for note in draft.notes)


def test_a_list_ending_at_the_screen_edge_is_a_question_not_an_alarm():
    draft = services.build_draft(his_upload(), his_upload().week)
    edge = [note for note in draft.notes if "edge of the screen" in note]
    assert len(edge) == 1 and "may be missing" not in edge[0] and "If the list goes on" in edge[0]


def test_a_position_only_in_the_balance_history_becomes_its_two_orders_to_check():
    submission = phone_upload((balance_screen(), balance_screen()))
    draft = services.build_draft(submission, submission.week)
    assert [(r.value("side"), r.value("fill_price")) for r in draft.rows] == [("buy", D("21500.000000")),
                                                                            ("sell", D("21530.25"))]
    opening = draft.rows[0]
    assert not opening.fields["closing_time"].flagged and opening.fields["closing_time"].reason == "opening_time"
    assert opening.marks == [scoring.TIME_UNKNOWN]
    assert draft.rows[1].value("pnl") == D("240.00")
    view = services.build_confirm_view(draft, submission)
    assert view.to_check == [] and [c.hint for c in view.rows[0].cells if c.hint] == [services.HINT_TEXT["opening_time"]]


def test_balance_history_entries_the_readers_disagree_on_are_left_out():
    other = balance_screen(action=CLOSE_TEXT.replace("21530.25", "21580.25"))
    submission = phone_upload((balance_screen(), other))
    draft = services.build_draft(submission, submission.week)
    assert draft.rows == [] and any("could not be read the same way twice" in n for n in draft.notes)


# --- charts ---------------------------------------------------------------------------------------

def chart_screen(**position) -> dict:
    values = {"qty": "-11.3704", "entry_price": "45,140.95", "open_pnl": "+4,099.14 USD", "stop_price": "45,684.93",
              "stop_pnl": "-6,185.27 USD", "target_price": "44,326.78", "target_pnl": "+9,257.44 USD"}
    values.update(position)
    values["confidence"] = {name: 1.0 for name in extraction.CHART_FIELDS}
    return {"screen_type": "chart", "headers_seen": [], "cut_off_top": False, "cut_off_bottom": False, "rows": [],
            "account": {"balance": None, "equity": None, "confidence": {"balance": 1.0, "equity": 1.0}},
            "balance_rows": [], "chart": {"symbol": "BTCUSD", "timeframe": "1h", "positions": [values],
                                          "confidence": {"symbol": 1.0, "timeframe": 1.0}}}


def plans_of(screen: dict) -> tuple[list, list[str]]:
    submission = phone_upload((screen, copy.deepcopy(screen)))
    draft = services.build_draft(submission, submission.week)
    return draft.plans, draft.notes


def test_a_chart_position_with_its_stop_and_target_is_read_into_a_plan():
    plans, notes = plans_of(chart_screen())
    (plan,) = plans
    assert (plan.side, plan.qty, plan.entry, plan.stop, plan.target) == (
        "short", D("11.3704"), D("45140.95"), D("45684.93"), D("44326.78"))
    assert plan.risk == D("6185.27") and plan.reward_risk.quantize(D("0.01")) == D("1.50")
    assert services.plan_checks(plan, D("100000")) == [
        ("warn", "Risks 6,185.27 if the stop is hit: 6.2% of the account."), ("good", "Reward to risk 1.50.")]
    assert len(notes) == 1 and "Add a screenshot of the History tab" in notes[0]  # a chart alone scores nothing


def test_a_lost_minus_sign_is_settled_by_where_the_lines_sit():
    (plan,), _ = plans_of(chart_screen(qty="11.3704"))
    assert plan.side == "short"


def test_the_position_and_stop_lines_read_the_other_way_round_are_put_right_by_the_amounts():
    (plan,), _ = plans_of(chart_screen(entry_price="45,684.93", stop_price="45,140.95", open_pnl="-6,185.27 USD",
                                       stop_pnl="+4,099.14 USD", qty="11.3704"))
    assert (plan.side, plan.entry, plan.stop, plan.stop_money, plan.open_pnl) == (
        "short", D("45140.95"), D("45684.93"), D("-6185.27"), D("4099.14"))


def test_a_chart_whose_figures_do_not_add_up_is_left_out_not_guessed():
    # Both readers took an indicator's price tag for the entry (seen on 2026-12-21).
    plans, notes = plans_of(chart_screen(entry_price="45,706.72", stop_price="45,140.95", open_pnl="-6,185.27 USD",
                                         stop_pnl=None, qty="11.3704"))
    assert plans == [] and any("left out rather than guessed" in note for note in notes)


def test_chart_lines_are_kept_as_orders_for_the_breakdown():
    (plan,), _ = plans_of(chart_screen())
    submission = phone_upload()
    kept = services.chart_orders(submission, [plan], date(2026, 12, 21))
    assert [(o.order_type, o.side, o.status, o.stop_price, o.limit_price) for o in kept] == [
        ("stop", "buy", "chart", D("45684.93"), None), ("limit", "buy", "chart", None, D("44326.78"))]
    submission.unfilled_orders.extend(kept)
    assert services.chart_orders(submission, [plan], date(2026, 12, 21)) == []  # the same chart twice adds nothing


# --- daily saves ----------------------------------------------------------------------------------

def test_an_open_week_has_a_leader_but_nobody_has_won_it_yet():
    starts = {"ann": D(100000), "sam": D(50000)}
    ends = {"ann": [D(101000)], "sam": [D(50112)]}
    running = scoring.season_summary(starts, ends, closed=[False])
    assert running.winners == ["ann"] and running.decided == [True]
    assert running.players["ann"].weeks_won == 0 and running.players["ann"].outcomes == [None]
    final = scoring.season_summary(starts, ends, closed=[True])
    assert final.players["ann"].weeks_won == 1 and final.players["sam"].outcomes == ["lost"]


def test_each_days_equity_moves_the_week_and_an_empty_one_keeps_the_last(db, storage):
    monday = upload(db, storage, "history_1")
    record = DayRecord(player_id=monday.player_id, week_id=monday.week_id, day=monday.week.week_start, batch=1)
    db.add(record)
    db.commit()
    confirm(db, monday, equity="100100.00")
    assert monday.end_equity == D("100100.00") and record.equity == D("100100.00")

    checked = (monday.reconciled, monday.reconcile_gap, monday.checks["reconciliation"])
    tuesday = upload(db, storage, "history_2")
    confirm(db, tuesday, equity="")  # nothing typed on Tuesday
    assert tuesday.end_equity == D("100100.00")  # Monday's still stands
    assert (tuesday.reconciled, tuesday.reconcile_gap, tuesday.checks["reconciliation"]) == checked  # and its check

    days = services.player_days(db, tuesday.player, tuesday.week, tuesday, open_for_late=True)
    monday_status = next(d for d in days if d.day == monday.week.week_start)
    assert monday_status.equity == D("100100.00") and monday_status.change == D("100.00")


def test_the_starting_balance_is_asked_for_once_and_saved_with_the_first_equity(db, storage):
    submission = upload(db, storage, "history_1", "account_summary")
    assert services.needs_start_balance(db, submission)
    draft = services.build_draft(submission, submission.week)
    view = services.build_confirm_view(draft, submission)
    form = {cell.name: cell.value for row in view.rows for cell in row.cells}
    for row in view.rows:
        for cell in row.cells:
            if cell.flagged:
                form[cell.name] = cell.value or (cell.candidates[0] if cell.candidates else "")
                form[cell.name + ".ok"] = "1"
    form.update({"end_equity": "100244.00", "start_equity": "abc"})
    assert "start_equity" in services.parse_confirmation(draft, form, submission.week).errors
    form["start_equity"] = "50,000"
    parsed = services.parse_confirmation(draft, form, submission.week)
    assert not parsed.errors and parsed.start_equity == D("50000")
    evaluation = services.evaluate(db, submission.player, submission.week, parsed.rows, parsed.end_equity,
                                   parsed.start_equity)
    assert evaluation.start_equity == D("50000")
    services.confirm_submission(db, submission, draft, parsed, evaluation)
    assert submission.player.start_equity == D("50000")
    assert not services.needs_start_balance(db, submission)  # fixed from now on


def test_a_worked_out_start_is_equity_less_the_days_closed_pnl():
    rec = checks.reconcile(D("236"), D("100000"), D("50232"), D("4"))
    closed = {"r1": scoring.Closure(D(4), D(21500), 1, D(242))}
    evaluation = services.Evaluation(D("100000"), rec, closed, {}, {})
    assert services.worked_out_start(evaluation, D("50232")) == D("50000")
    assert services.worked_out_start(evaluation, D("50112")) is None  # 49,880: a trade is missing, not a start
    assert services.worked_out_start(services.Evaluation(D("100000"), rec, {}, {}, {}), D("50232")) is None  # nothing closed
    evaluation.open_positions = {"BTCUSD": D(1)}
    assert services.worked_out_start(evaluation, D("50232")) is None  # open P&L moves equity too


# --- the check page as an iPhone gets it ------------------------------------------------------------

def test_the_check_page_names_the_day_asks_for_the_start_once_and_never_blocks_save(site, monkeypatch):
    """No `required` on the confirmed boxes: on an iPhone they sit off the screen in a wide table and
    Safari refused to save without saying where. The server checks them; the page lists them."""
    import json

    from app.models import Season
    from tests.test_day_pages import WEDNESDAY

    client, Made, _ = site
    tuesday = "2026-11-10"
    with Made() as db:
        season = db.scalar(select(Season))
        week = db.scalar(select(Week).where(Week.week_start == date(2026, 11, 9)))
        if week is None:
            week = Week(season_id=season.id, week_start=date(2026, 11, 9), week_end=date(2026, 11, 15))
            db.add(week)
            db.flush()
        submission = Submission(player_id=2, week_id=week.id, end_equity=None, notes="", latest_batch=1, confirmed_batch=0)
        db.add(submission)
        db.flush()
        upload_ = his_upload()
        for capture in upload_.captures:
            stored = Capture(submission_id=submission.id, kind="image", stored_path=f"s/{capture.id}.png",
                             sha256=f"{capture.id:064d}", frame_index=None, batch=1)
            db.add(stored)
            db.flush()
            for reading in capture.extractions:
                raw = json.loads(json.dumps(reading.raw_json).replace("2026-12-21", tuesday))
                if reading.pass_no == 2 and capture.id == 1:  # one doubtful cell, to be listed and checked
                    raw["rows"][0]["qty"] = "5"
                db.add(Extraction(capture_id=stored.id, pass_no=reading.pass_no, raw_json=raw, model="m"))
        db.add(DayRecord(player_id=2, week_id=week.id, day=date(2026, 11, 10), batch=1))
        db.commit()
        submission_id = submission.id

    html = client.get(f"/submit/{submission_id}/confirm").text
    assert "Check Tuesday" in html and ">Save Tuesday<" in html
    assert "data-ok required" not in html and " required" not in html.split("data-confirm-form", 1)[1].split("</form>", 1)[0]
    assert "1 cell to check before saving" in html and 'href="#cell-r0-qty"' in html and 'id="cell-r0-qty"' in html
    assert 'name="start_equity"' in html and "Starting balance" in html
    assert "Equity now" in html and 'value="50112.00"' in html
    assert "End-of-week" not in html and "Save week" not in html

    # The server still refuses an unconfirmed doubtful cell, and says so on the page.
    form = {"r0.qty": "4", "end_equity": "50112.00", "start_equity": "49,880.00"}
    for key, value in re.findall(r'name="(r\d+\.(?!delete")[a-z_]+)" value="([^"]*)"', html):
        form.setdefault(key, value)
    refused = client.post(f"/submit/{submission_id}/confirm", data=form)
    assert refused.status_code == 400 and "Not saved yet" in refused.text, re.findall(r"notice-title\">([^<]*)", refused.text)

    too_big = client.post(f"/submit/{submission_id}/confirm", data={**form, "r0.qty.ok": "1", "start_equity": "9" * 20})
    assert too_big.status_code == 400 and "Enter your starting balance as a number greater than 0." in too_big.text

    form["r0.qty.ok"] = "1"
    saved = client.post(f"/submit/{submission_id}/confirm", data=form, follow_redirects=False)
    assert saved.status_code == 303, saved.text[:2000]
    with Made() as db:
        sam = db.get(Player, 2)
        assert sam.start_equity == D("49880.00")
        record = db.scalar(select(DayRecord).where(DayRecord.player_id == 2))
        assert record.equity == D("50112.00") and record.confirmed_at is not None
    assert WEDNESDAY  # the calendar the site fixture holds
