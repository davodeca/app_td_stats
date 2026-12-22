"""Whatever a player sends, the day can be saved (2026-12-22).

Charts were refused before a reader saw them, one bad file threw away the whole upload, one
odd answer stopped every other picture, and pictures read by an older instruction were never
read again. Each test here is one of those, or a case next to it.
"""
from __future__ import annotations

import copy
import io
import json
import random
import re
from datetime import date, datetime
from decimal import Decimal

import pytest
from PIL import Image
from sqlalchemy import select

from app import extraction, main, scoring, services
from app.gemini import GeminiClient, GeminiError
from app.models import Capture, DayRecord, Extraction, Player, Season, Submission, Trade, Week
from tests.conftest import FIXTURES
from tests.test_daily import FixtureReader, confirm, db, storage, upload  # noqa: F401 (pytest fixtures)
from tests.test_daily_reading import (
    CLOSE_TEXT, ENTRY, STOP, SYMBOL, TARGET, balance_screen, card, chart_screen, his_upload, orders_screen, phone_upload,
    plans_of,
)
from tests.test_day_pages import site  # noqa: F401 (pytest fixture)
from tests.test_quality import chart_picture

D = Decimal


def both(screen: dict) -> tuple[dict, dict]:
    return screen, copy.deepcopy(screen)


def draft_of(*screens: dict) -> tuple[Submission, services.Draft]:
    submission = phone_upload(*(both(s) for s in screens))
    return submission, services.build_draft(submission, submission.week)


def photo() -> bytes:
    exif = Image.Exif()
    exif[0x829A] = 0.0166
    out = io.BytesIO()
    Image.open(FIXTURES / "history_1.png").convert("RGB").save(out, "JPEG", exif=exif)
    return out.getvalue()


# --- the upload -------------------------------------------------------------------------------------

def test_a_chart_goes_through_with_the_history(db, storage):
    files = [services.Upload("history_1.png", (FIXTURES / "history_1.png").read_bytes(), "image/png"),
             services.Upload("IMG_0042.PNG", chart_picture(), "image/png")]
    prepared, warnings = services.prepare_uploads(files, services.get_settings())
    assert len(prepared) == 2 and warnings == []


def test_one_file_that_cannot_be_used_does_not_stop_the_others():
    files = [services.Upload("chart.png", chart_picture(), "image/png"),
             services.Upload("photo.jpg", photo(), "image/jpeg"),
             services.Upload("notes.pdf", b"%PDF", "application/pdf"),
             services.Upload("empty.png", b"", "image/png")]
    prepared, warnings = services.prepare_uploads(files, services.get_settings())
    assert [p.label for p in prepared] == ["File 1 (chart.png)"]
    assert len(warnings) == 3 and all(w.startswith("Left out: File ") for w in warnings)
    with pytest.raises(services.SubmissionError) as caught:
        services.prepare_uploads(files[1:], services.get_settings())
    assert len(caught.value.messages) == 3


def test_a_picture_without_a_name_or_a_type_is_opened_anyway():
    for name, kind in (("image", ""), ("blob", "application/octet-stream"), ("a.webp", "image/webp")):
        prepared, _ = services.prepare_uploads([services.Upload(name, chart_picture(), kind)], services.get_settings())
        assert len(prepared) == 1


# --- readings from an older instruction ---------------------------------------------------------------

class Counting:
    provider, model, ready, on_wait = "gemini", "counting", True, None

    def __init__(self, answers):
        self.answers, self.asked = answers, 0

    def extract(self, *args, **kwargs):
        self.asked += 1
        answer = self.answers(self.asked) if callable(self.answers) else self.answers
        if isinstance(answer, Exception):
            raise answer
        return copy.deepcopy(answer)


@pytest.fixture
def reading(db, storage, monkeypatch):
    """store + read with a client of the test's own, through the real run_pass."""
    monkeypatch.setattr(services, "run_pass", lambda client, item, pass_no: client.extract(item, pass_no))

    def send(client, *files, mode="add"):
        player, week = db.scalar(select(Player).where(Player.name == "Ann")), db.scalar(select(Week))
        submission = services.store_submission(
            db, storage, client, player=player, week=week, end_equity=None, notes="", mode=mode,
            uploads=[services.Upload(f"{i}.png", data, "image/png") for i, data in enumerate(files)],
        )
        return submission, services.read_captures(db, storage, client, submission.id)
    return send


CHART_ONLY = chart_screen()


def test_a_picture_read_before_the_reader_learned_more_is_read_again_when_sent_again(db, reading, monkeypatch):
    client = Counting(CHART_ONLY)
    picture = chart_picture()
    submission, _ = reading(client, picture)
    assert client.asked == 2 and services.outdated_captures(submission) == []
    reading(client, picture)  # the same picture, pressed twice: kept once and nothing is read
    assert client.asked == 2 and len(submission.captures) == 1

    monkeypatch.setattr(extraction, "READER_VERSION", "newer")
    assert len(services.outdated_captures(submission)) == 1
    submission, progress = reading(client, picture)
    assert client.asked == 4 and progress.finished and len(submission.captures) == 1
    assert services.outdated_captures(submission) == []


def test_the_read_again_button_drops_only_outdated_readings(db, storage, reading, monkeypatch):
    client = Counting(CHART_ONLY)
    submission, _ = reading(client, chart_picture())
    assert services.forget_readings(db, submission) == 0
    monkeypatch.setattr(extraction, "READER_VERSION", "newer")
    assert services.forget_readings(db, submission) == 1
    assert not services.reading_progress(submission).finished
    assert services.read_captures(db, storage, client, submission.id).finished and client.asked == 4


# --- one odd picture ----------------------------------------------------------------------------------

def test_a_picture_no_reader_can_answer_for_does_not_hold_up_the_day(db, storage, reading):
    def answers(n: int):  # the first picture: nonsense every time; the second: fine
        return GeminiError("bad_response", "Gemini did not return valid JSON for the schema.") if n <= 4 else CHART_ONLY

    submission, progress = reading(Counting(answers), chart_picture(), chart_picture((1200, 1600)))
    assert progress.finished
    draft = services.build_draft(submission, submission.week)
    assert any("Capture 1 could not be read" in note for note in draft.notes) and len(draft.plans) == 1
    assert len(services.outdated_captures(submission)) == 1  # and it can be read again with the button


def test_a_reading_that_failed_once_is_asked_for_again_before_giving_up(reading):
    client = Counting(lambda n: GeminiError("bad_response", "cut off") if n == 1 else CHART_ONLY)
    submission, progress = reading(client, chart_picture())
    assert progress.finished and client.asked == 3 and services.outdated_captures(submission) == []


def test_a_quota_still_stops_the_run_and_keeps_what_was_read(reading):
    client = Counting(lambda n: CHART_ONLY if n == 1 else GeminiError("quota_exhausted", "used up"))
    _, progress = reading(client, chart_picture())
    assert progress.state == "failed" and progress.done == 1


def test_a_picture_read_only_once_goes_to_the_player_cell_by_cell():
    good = orders_screen([card(1.0, **ENTRY)], cut_off_bottom=False)
    submission = phone_upload((good, extraction.failed_reading("cut off")))
    draft = services.build_draft(submission, submission.week)
    view = services.build_confirm_view(draft, submission)
    assert len(draft.rows) == 1 and view.flagged_total >= 5
    assert any("could only be read once" in note for note in draft.notes)
    symbol = next(cell for cell in view.rows[0].cells if cell.field == "symbol")
    assert symbol.flagged and symbol.candidates == [SYMBOL]


SEED = 20261222
ODD = [None, [], {}, "", "abc", 0, -1, 3.5, True, "1,5", "∞", "NaN", ["x"], [None], [[]], {"a": 1}, "9" * 60,
       "2026-13-45 99:99:99", [{"confidence": 1}], {"confidence": None}]


def mangle(value, rng: random.Random):
    if rng.random() < 0.12:
        return rng.choice(ODD)
    if isinstance(value, dict):
        return {k: mangle(v, rng) for k, v in value.items() if rng.random() > 0.04}
    if isinstance(value, list):
        return [mangle(v, rng) for v in value]
    return value


def test_no_answer_however_odd_breaks_the_draft_or_the_page():
    from tests.test_trade_history import LEFT, RIGHT, prices, sizes, trade_screen
    screens = [orders_screen([card(1.0, **TARGET), card(0.0, **STOP)], cut_off_bottom=True), balance_screen(), chart_screen(),
               trade_screen(prices(), headers=LEFT), trade_screen(sizes(), headers=RIGHT, who="Other")]
    rng = random.Random(SEED)
    for _ in range(1500):
        submission = phone_upload(*((mangle(s, rng), mangle(s, rng)) for s in screens))
        draft = services.build_draft(submission, submission.week)
        view = services.build_confirm_view(draft, submission)
        form = {c.name: c.value or (c.candidates[0] if c.candidates else "") for r in view.rows for c in r.cells}
        form.update({f"{c.name}.ok": "1" for r in view.rows for c in r.cells})
        services.parse_confirmation(draft, {**form, "end_equity": view.equity.value}, submission.week)
        services.equity_status(draft, D(1))
        for plan in draft.plans:
            services.plan_checks(plan, D(50000))
        services.chart_orders(submission, draft.plans, date(2026, 12, 21))


# --- what a computer's screenshot shows -----------------------------------------------------------------

def test_a_chart_above_the_order_list_is_read_with_it():
    screen = orders_screen([card(1.0, **ENTRY)], cut_off_bottom=False)
    screen["chart"] = chart_screen()["chart"]
    _, draft = draft_of(screen)
    assert len(draft.rows) == 1 and len(draft.plans) == 1
    other = {**copy.deepcopy(screen), "screen_type": "chart"}  # the readers name the same picture differently
    submission = phone_upload((screen, other))
    draft = services.build_draft(submission, submission.week)
    assert len(draft.rows) == 1 and len(draft.plans) == 1
    assert not any("disagree" in note for note in draft.notes)


# --- the History tab lists everything -------------------------------------------------------------------

def test_orders_of_other_weeks_are_left_out_not_put_to_the_player():
    old = {**ENTRY, "closing_time": "2026-12-15 10:00:00", "placing_time": "2026-12-15 09:00:00", "order_id": "800000"}
    submission, draft = draft_of(orders_screen([card(1.0, **ENTRY), card(1.0, **old)], cut_off_bottom=False))
    assert len(draft.rows) == 1 and services.build_confirm_view(draft, submission).flagged_total == 0
    assert any("1 order from other weeks was left out" in note for note in draft.notes)


def test_a_position_closed_in_another_week_is_not_added_from_the_balance_history():
    screen = balance_screen()
    screen["balance_rows"][0]["time"] = "2026-12-18 16:40:31"
    _, draft = draft_of(screen)
    assert draft.rows == [] and any("no closed position of this week shows" in note for note in draft.notes)


# --- the Balance History against the orders ---------------------------------------------------------------

def saved(**values) -> Trade:
    base = dict(symbol=SYMBOL, side="buy", qty=D(4), fill_price=D("21500.00"), closing_time=datetime(2026, 12, 21, 10, 0),
                order_id="1", commission=D(0))
    return Trade(**{**base, **values})


def test_a_position_opened_on_an_earlier_day_is_not_opened_twice():
    submission = phone_upload(both(balance_screen()))
    submission.trades.append(saved())
    draft = services.build_draft(submission, submission.week)
    assert [r.value("side") for r in draft.rows] == ["sell"]
    submission.trades[0].qty = D(1)  # only a part of it is known: the rest was opened somewhere
    draft = services.build_draft(submission, submission.week)
    assert [(r.value("side"), r.value("qty")) for r in draft.rows] == [("buy", D(3)), ("sell", D(4))]


def test_the_opening_order_in_the_pictures_is_not_added_again_when_its_close_is_missing():
    _, draft = draft_of(orders_screen([card(1.0, **ENTRY)], cut_off_bottom=False), balance_screen())
    assert [r.value("side") for r in draft.rows] == ["buy", "sell"]
    assert draft.rows[0].value("closing_time") == "2026-12-21T16:02:09"


def test_a_close_filled_in_parts_gets_the_sum_and_adds_no_rows():
    screen = balance_screen()
    parts = []
    for qty, price, realized in (("1", "21530.00", "+60.00"), ("3", "21530.33", "+182.00")):
        entry = copy.deepcopy(screen["balance_rows"][0])
        entry["action"] = CLOSE_TEXT.replace("for 4 units", f"for {qty} units").replace("21530.25", price)
        entry["realized_pnl"] = realized
        parts.append(entry)
    screen["balance_rows"] = parts
    _, draft = draft_of(orders_screen([card(1.0, **TARGET), card(1.0, **ENTRY)], cut_off_bottom=False), screen)
    assert len(draft.rows) == 2
    assert next(r for r in draft.rows if r.value("side") == "sell").value("pnl") == D("238.00")  # 242 less 4 commission


def test_an_order_that_turns_the_position_round_is_recognised():
    flip = {**TARGET, "qty": "8"}
    _, draft = draft_of(orders_screen([card(1.0, **flip), card(1.0, **ENTRY)], cut_off_bottom=False), balance_screen())
    assert len(draft.rows) == 2


def test_the_same_balance_history_twice_adds_its_position_once():
    _, draft = draft_of(balance_screen(), balance_screen())
    assert [r.value("side") for r in draft.rows] == ["buy", "sell"]


def test_a_symbol_with_and_without_its_exchange_is_one_instrument():
    fills = [services.Fill("MNQH2027", "buy", D(4), D(21500), D(0), None, datetime(2026, 12, 21, 10)),
             services.Fill(SYMBOL, "sell", D(4), D(21510), D(0), None, datetime(2026, 12, 21, 11))]
    assert scoring.pair_fifo(fills)[1].gross == D(80) and scoring.open_positions(fills) == {}
    bare = {k: (v.replace("CME_MINI:", "") if k == "symbol" else v) for k, v in ENTRY.items() if k != "order_id"}
    full = {k: v for k, v in ENTRY.items() if k != "order_id"}
    _, draft = draft_of(orders_screen([card(1.0, **bare)], cut_off_bottom=False),
                        orders_screen([card(1.0, **full)], cut_off_bottom=False))
    assert len(draft.rows) == 1 and draft.rows[0].value("symbol") == SYMBOL and not draft.rows[0].flagged


def test_a_chart_line_never_hides_an_order_of_the_same_size():
    submission = phone_upload(both(orders_screen([card(1.0, **{**TARGET, "closing_time": "2026-12-21 23:59:30"})],
                                                 cut_off_bottom=False)))
    plan = services.ChartPlan(1, SYMBOL, None, 1, D(4), D(21500), D(21470), None, D(21530), None, None)
    submission.unfilled_orders.extend(services.chart_orders(submission, [plan], date(2026, 12, 21)))
    submission.unfilled_orders[0].order_id = None
    row = card(1.0, **{**TARGET, "closing_time": "2026-12-21 23:59:30", "order_id": None})
    submission.captures[0].extractions[0].raw_json["rows"] = [row]
    submission.captures[0].extractions[1].raw_json["rows"] = [row]
    assert len(services.build_draft(submission, submission.week).rows) == 1


# --- charts --------------------------------------------------------------------------------------------------

def test_a_stop_moved_into_profit_is_kept_and_risks_nothing():
    (plan,), _ = plans_of(chart_screen(stop_price="44,900.95", stop_pnl="+2,728.90 USD"))
    assert plan.side == "short" and plan.locked and plan.risk == 0 and plan.stop_result == D("2728.90")
    assert ("good", "The stop is past the entry: hitting it keeps 2,728.90.") in services.plan_checks(plan, D(50000))
    (even,), _ = plans_of(chart_screen(stop_price="45,140.95", stop_pnl="0.00 USD"))
    assert ("good", "The stop is at the entry: nothing is at risk.") in services.plan_checks(even, D(50000))


def test_a_lone_stop_in_profit_keeps_the_side_the_size_says():
    (plan,), _ = plans_of(chart_screen(stop_price="44,900.95", stop_pnl="+2,728.90 USD", target_price=None, target_pnl=None))
    assert plan.side == "short" and plan.locked


TAGS = ["46,078.27", "45,706.72", "45,684.93", "45,335.16", "45,140.95", "44,963.60", "44,780.44", "44,592.04", "44,326.78"]


@pytest.mark.parametrize("one, two", [
    # What two readers really returned for one phone chart on 2026-12-21: the size without its minus,
    # the stop and the position the wrong way round, an indicator's tag for a line's.
    (dict(entry_price="45,706.72", stop_price="45,140.95"), dict(entry_price="45,684.93", stop_price="45,140.95")),
    (dict(entry_price="45,706.72", stop_price="45,140.95"), dict(entry_price="45,706.72", stop_price="45,140.95")),
    (dict(entry_price=None, stop_price=None, target_price="44,592.04"), dict(entry_price="45,335.16", stop_price="44,963.60")),
])
def test_the_amounts_say_which_tag_is_which_line(one, two):
    mixed = dict(qty="11.3704", open_pnl="-6,185.27 USD", stop_pnl="+4,099.14 USD")
    screens = [chart_screen(**mixed, **one), chart_screen(**mixed, **two)]
    for screen in screens:
        screen["chart"]["price_tags"] = list(TAGS)
    submission = phone_upload(tuple(screens))
    (plan,) = services.build_draft(submission, submission.week).plans
    assert (plan.side, plan.entry, plan.stop, plan.stop_money, plan.target, plan.open_pnl) == (
        "short", D("45140.95"), D("45684.93"), D("-6185.27"), D("44326.78"), D("4099.14"))


def test_a_long_futures_position_with_only_a_stop_is_solved_by_the_last_price():
    """8 MNQ at 28,027.75, stop 27,990.00 (-604), last price 28,040.25 (+200)."""
    screen = chart_screen(qty="8", entry_price="28,031.50", open_pnl="+200.00", stop_price="27,990.00", stop_pnl="-604.00",
                          target_price=None, target_pnl=None)
    screen["chart"].update(symbol="MNQ1!", price_tags=["28,040.25", "28,031.50", "28,027.75", "27,990.00", "27,985.00"])
    (plan,), _ = plans_of(screen)
    assert (plan.side, plan.entry, plan.stop, plan.risk) == ("long", D("28027.75"), D("27990.00"), D("604.00"))


def test_tags_that_fit_two_ways_are_not_chosen_between():
    screen = chart_screen(qty="1", entry_price=None, open_pnl=None, stop_price=None, stop_pnl="-10", target_price=None,
                          target_pnl="+20")
    screen["chart"]["price_tags"] = ["130", "120", "110", "100", "90"]  # 100/90/120 and 110/100/130 both fit
    plans, notes = plans_of(screen)
    assert plans == [] and any("left out rather than guessed" in n for n in notes)


def test_an_open_pnl_beyond_the_stop_is_not_a_position_that_is_open():
    plans, _ = plans_of(chart_screen(open_pnl="-9,000.00 USD"))
    assert plans == []


def test_two_lines_off_by_the_same_factor_prove_each_other():
    """USDJPY prints dollars for a yen move, and a contract this app does not know has its own point value."""
    values = dict(qty="100000", entry_price="150.000", stop_price="149.000", target_price="152.000", open_pnl="0")
    screen = chart_screen(**values, stop_pnl="-666.67", target_pnl="+1,333.33")
    screen["chart"]["symbol"] = "USDJPY"
    (plan,), _ = plans_of(screen)
    assert plan.risk == D("666.67") and plan.reward_risk.quantize(D("0.1")) == D("2.0")
    screen["chart"]["positions"][0]["target_pnl"] = "+900.00"
    assert plans_of(screen)[0] == []


def test_an_unsure_reading_is_kept_when_the_amounts_prove_it():
    screen = chart_screen()
    screen["chart"]["positions"][0]["confidence"]["entry_price"] = 0.6
    screen["chart"]["confidence"]["symbol"] = 0.7
    assert len(plans_of(screen)[0]) == 1
    for name in ("stop_pnl", "target_pnl"):
        screen["chart"]["positions"][0][name] = None
    assert plans_of(screen)[0] == []  # nothing on the chart bears it out


def test_one_reader_names_the_exchange_and_the_other_does_not():
    one, two = chart_screen(), chart_screen()
    two["chart"]["symbol"] = "BITSTAMP:BTCUSD"
    submission = phone_upload((one, two))
    (plan,) = services.build_draft(submission, submission.week).plans
    assert plan.symbol == "BTCUSD"


# --- the equity ------------------------------------------------------------------------------------------------

def test_pictures_with_different_equities_ask_which_is_the_latest():
    later = balance_screen()
    later["account"]["equity"] = "50,140.00"
    submission, draft = draft_of(orders_screen([card(1.0, **ENTRY)], cut_off_bottom=False), later)
    view = services.build_confirm_view(draft, submission)
    assert view.equity.flagged and view.equity.value == "" and view.equity.candidates == ["50112.00", "50140.00"]
    assert "Pick the latest one" in view.equity.reason and view.to_check[-1]["where"] == "Equity now"
    assert services.equity_status(draft, D("50140.00"))[0] == "verified"
    assert services.equity_status(draft, D("50150.00"))[0] == "differs"


def test_an_equity_typed_with_an_older_upload_is_a_start_only_where_no_picture_shows_one():
    submission, draft = draft_of(chart_screen())
    submission.end_equity = D("50100")
    assert services.build_confirm_view(draft, submission).equity.value == "50100.00"
    submission, draft = draft_of(balance_screen())
    submission.end_equity = D("50100")
    assert services.build_confirm_view(draft, submission).equity.value == "50112.00"


# --- typing on a phone --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("typed, value", [
    ("50112,50", "50112.50"), ("1,5", "1.5"), ("-12,25", "-12.25"), ("\u221212,25", "-12.25"), ("\u20135", "-5"),
    ("1.234,50", "1234.50"), ("50 112,50", "50112.50"), ("52,016", "52016"), ("52,016.00", "52016.00"), ("7", "7"), ("", None),
])
def test_a_keypad_with_a_comma_can_type_every_number(typed, value):
    assert extraction.parse_typed_number(typed) == (None if value is None else D(value))


@pytest.mark.parametrize("typed", ["abc", "1,2,3", "1.2.3", "12,", ",5", "1,234,5"])
def test_what_is_not_a_number_is_still_refused(typed):
    with pytest.raises(extraction.Unparseable):
        extraction.parse_typed_number(typed)


def test_the_readers_text_keeps_the_strict_rule():
    with pytest.raises(extraction.Unparseable):
        extraction.parse_number("50112,50")


def test_values_the_database_cannot_hold_are_refused_on_the_page():
    submission, draft = draft_of(orders_screen([card(1.0, **ENTRY)], cut_off_bottom=False))
    view = services.build_confirm_view(draft, submission)
    form = {c.name: c.value for c in view.rows[0].cells}
    parsed = services.parse_confirmation(draft, {**form, "r0.qty": "9" * 20, "r0.symbol": "X" * 41}, submission.week)
    assert set(parsed.errors) == {"r0.qty", "r0.symbol"}


# --- the page ------------------------------------------------------------------------------------------------------

def seeded(Made, *screens: dict, day: str = "2026-11-10") -> int:
    with Made() as session:
        season = session.scalar(select(Season))
        week = session.scalar(select(Week).where(Week.week_start == date(2026, 11, 9)))
        if week is None:
            week = Week(season_id=season.id, week_start=date(2026, 11, 9), week_end=date(2026, 11, 15))
            session.add(week)
            session.flush()
        submission = Submission(player_id=2, week_id=week.id, end_equity=None, notes="", latest_batch=1, confirmed_batch=0)
        session.add(submission)
        session.flush()
        for number, screen in enumerate(screens, 1):
            raw = json.loads(json.dumps(screen).replace("2026-12-21", day))
            capture = Capture(submission_id=submission.id, kind="image", stored_path=f"s/{number}.png",
                              sha256=f"{number:064d}", frame_index=None, batch=1)
            capture.extractions = [Extraction(pass_no=n, raw_json=raw, model="m") for n in (1, 2)]
            session.add(capture)
        session.add(DayRecord(player_id=2, week_id=week.id, day=date.fromisoformat(day), batch=1))
        session.commit()
        return submission.id


def fields(html: str) -> dict:
    return dict(re.findall(r'name="(r\d+\.(?!delete")[a-z_]+|end_equity|start_equity)" value="([^"]*)"', html))


def test_a_day_saved_without_equity_with_a_pnl_that_is_off_shows_the_page(site):
    client, Made, _ = site
    wrong = balance_screen(realized="+999.00 USD")
    wrong["account"] = {"balance": None, "equity": None, "confidence": {"balance": 1.0, "equity": 1.0}}
    orders = orders_screen([card(1.0, **TARGET), card(1.0, **ENTRY)], cut_off_bottom=False)
    orders["account"] = wrong["account"]
    sid = seeded(Made, orders, wrong)
    html = client.get(f"/submit/{sid}/confirm").text
    assert "does not match the arithmetic" in html
    again = client.post(f"/submit/{sid}/confirm", data=fields(html))
    assert again.status_code == 200 and "does not match the arithmetic" in again.text and "gap badge" not in again.text
    saved_ = client.post(f"/submit/{sid}/confirm", data={**fields(html), "accept_gap": "1"}, follow_redirects=False)
    assert saved_.status_code == 303 and client.get(saved_.headers["location"]).status_code == 200


def test_a_position_still_open_is_not_a_gap(site):
    client, Made, _ = site
    sid = seeded(Made, orders_screen([card(1.0, **ENTRY)], cut_off_bottom=False))
    html = client.get(f"/submit/{sid}/confirm").text
    assert "Reconciliation gap" not in html
    form = {**fields(html), "start_equity": "50000"}
    saved_ = client.post(f"/submit/{sid}/confirm", data=form, follow_redirects=False)
    assert saved_.status_code == 303, "a day with a position open saves without a warning to accept"
    week = client.get(saved_.headers["location"]).text
    assert "the rest is the open position" in week and "badge-gap" not in week


def test_the_starting_balance_is_filled_in_once_the_doubtful_cells_are_settled(site):
    client, Made, _ = site
    unsure = card(1.0, **ENTRY)
    unsure["confidence"]["qty"] = 0.5  # one doubtful cell, so the first page could not work it out
    orders = orders_screen([card(1.0, **TARGET), unsure], cut_off_bottom=False)
    orders["account"]["equity"] = "50,234.00"  # 50,000 + 242 - 8 commission
    sid = seeded(Made, orders)
    html = client.get(f"/submit/{sid}/confirm").text
    form = {**fields(html), "r1.qty.ok": "1"}
    assert form["start_equity"] == "100000.00"
    first = client.post(f"/submit/{sid}/confirm", data=form, follow_redirects=False)
    assert first.status_code == 200 and "One thing before it saves" in first.text
    assert fields(first.text)["start_equity"] == "50000.00" and "Reconciliation gap" not in first.text
    second = client.post(f"/submit/{sid}/confirm", data={**fields(first.text), "r1.qty.ok": "1"}, follow_redirects=False)
    assert second.status_code == 303
    with Made() as session:
        assert session.get(Player, 2).start_equity == D(50000)


def test_outdated_readings_offer_to_be_read_again(site, monkeypatch):
    client, Made, viewer = site
    sid = seeded(Made, orders_screen([card(1.0, **ENTRY)], cut_off_bottom=False))
    html = client.get(f"/submit/{sid}/confirm").text
    assert "can be read better now" in html and 'name="again" value="1"' in html
    started = []
    monkeypatch.setattr(main.jobs, "start_reading", lambda *a, **k: started.append(a[0]) or True)
    monkeypatch.setattr(main, "get_storage", lambda: object())
    left = {"calls_left": 40, "calls_cap": 40, "own_keys": []}
    monkeypatch.setattr(main, "reading_budget", lambda request, db: dict(left))
    assert client.post(f"/submit/{sid}/read", follow_redirects=False).status_code == 303
    assert started == []  # without the button's word, readings that exist are kept
    left["calls_left"] = 1
    assert client.post(f"/submit/{sid}/read", data={"again": "1"}, follow_redirects=False).status_code == 303
    assert started == []  # nor when there are no readings left to replace them with
    assert "used up, so this can be done from" in client.get(f"/submit/{sid}/confirm").text
    left["calls_left"] = 40
    assert client.post(f"/submit/{sid}/read", data={"again": "1"}, follow_redirects=False).status_code == 303
    assert started == [sid]
    with Made() as session:
        assert session.scalar(select(Extraction.id).limit(1)) is None


def test_another_player_cannot_have_it_read_again(site, monkeypatch):
    client, Made, viewer = site
    sid = seeded(Made, orders_screen([card(1.0, **ENTRY)], cut_off_bottom=False))
    from app.auth import Viewer
    viewer["who"] = Viewer(7, "Eve", False, "p3")
    assert client.post(f"/submit/{sid}/read", data={"again": "1"}, follow_redirects=False).status_code == 403


def test_the_form_takes_any_picture_the_phone_offers(site):
    client, _, _ = site
    html = client.get("/submit").text
    assert 'accept="image/*,' in html


def test_a_gemini_key_that_is_refused_is_about_the_key_not_the_picture():
    import httpx

    def handler(request):
        return httpx.Response(400, json={"error": {"message": "API key not valid. Please pass a valid API key."}})

    client = GeminiClient("k", "m", http=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(GeminiError) as caught:
        client.extract(b"x", "image/png", "Read.", {})
    assert caught.value.kind == "not_configured"
