"""The Trade history tab, two accounts in one upload, and a check page that asks for little (2026-12-22).

A player sent the Trade history in two halves (the phone's screen is narrower than the table), the
Balance History of another account and two pictures that were no trades at all. The reader knew none
of it, so the page asked about nearly every cell. The figures here are made up; the shapes are not.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app import analysis, checks, extraction, scoring, services, trades
from app.extraction import FieldResult
from app.models import Capture, Extraction, Player, Season, Submission, Trade, Week
from tests.test_daily_reading import ACCOUNT, CLOSE_TEXT, NO_CHART, SYMBOL, balance_screen, card, orders_screen, phone_upload
from tests.test_day_pages import site  # noqa: F401 (pytest fixture)

D = Decimal
GOLD = "OANDA:XAUUSD"
LEFT = ["Symbol", "Side", "Type", "Date and time", "Order ID", "Price"]  # the table as it opens
RIGHT = ["Symbol", "Size", "Net PnL", "Return", "Commission", "Cumulative PnL"]  # swiped to its end


def account(name="Main", equity="50,112.00") -> dict:
    return {**copy.deepcopy(ACCOUNT), "name": name, "balance": None, "equity": equity,
            "confidence": {"balance": 1.0, "equity": 1.0, "name": 1.0}}


def block(**values) -> dict:
    row = {name: values.get(name) for name in extraction.TRADE_FIELDS}
    row["confidence"] = {name: 1.0 for name in extraction.TRADE_FIELDS}
    return row


def trade_screen(*blocks: dict, headers=LEFT, who="Main", equity="50,112.00") -> dict:
    return {"screen_type": "trade_history", "headers_seen": list(headers), "cut_off_top": False, "cut_off_bottom": True,
            "rows": [], "account": account(who, equity), "balance_rows": [], "trade_rows": list(blocks), "chart": NO_CHART}


def prices(**changes) -> dict:
    return block(**{**dict(
        symbol=SYMBOL, side="LONG", entry_time="Dec 21, 2026, 15:58", entry_price="21,500.00", entry_order_id="900000",
        exit_time="Dec 21, 2026, 16:40", exit_price="21,530.25", exit_order_id="900002"), **changes})


def sizes(**changes) -> dict:
    return block(**{**dict(symbol=SYMBOL, qty="4", net_pnl="+238.00 USD", commission="4.00 USD"), **changes})


OLD = dict(symbol=GOLD, entry_time="Nov 20, 2026, 13:22", entry_price="4,010.10", entry_order_id="700000",
           exit_time="Nov 30, 2026, 01:25", exit_price="4,020.10", exit_order_id="700009")


def draft_of(*screens, pick=None):
    submission = phone_upload(*(s if isinstance(s, tuple) else (s, copy.deepcopy(s)) for s in screens))
    draft = services.build_draft(submission, submission.week, pick)
    return submission, draft, services.build_confirm_view(draft, submission)


def told(row, *names):
    return tuple(row.value(name) for name in names)


# --- one trade, told by several pictures ----------------------------------------------------------------

def test_two_halves_of_the_table_become_two_orders_with_nothing_to_check():
    _, draft, view = draft_of(trade_screen(prices()), trade_screen(sizes(), headers=RIGHT))
    assert [told(r, "side", "qty", "fill_price", "order_id") for r in draft.rows] == [
        ("buy", D(4), D("21500.00"), "900000"), ("sell", D(4), D("21530.25"), "900002")]
    assert draft.rows[0].value("pnl") is None and told(draft.rows[1], "pnl", "commission") == (D("238.00"), D("4.00"))
    assert view.to_check == [] and draft.asks == []
    parsed = services.parse_confirmation(draft, {c.name: c.value for r in view.rows for c in r.cells}, phone_upload().week)
    assert not parsed.errors


def test_the_number_in_the_logo_is_not_a_size():
    """Both readers took the 100 of the Nasdaq futures' logo for the size: no Size column was printed."""
    _, draft, view = draft_of(trade_screen(prices(qty="100")), trade_screen(sizes(), headers=RIGHT))
    assert {r.value("qty") for r in draft.rows} == {D(4)} and view.to_check == []


def test_a_size_nobody_shows_is_asked_for_and_says_where_it_is():
    _, draft, view = draft_of(trade_screen(prices()))
    assert [item["where"] for item in view.to_check] == ["Order 1, qty", "Order 2, qty"]
    assert "sideways" in view.to_check[0]["reason"]


def test_a_block_cut_by_the_edge_is_joined_by_its_order_id():
    cut = block(symbol=GOLD, exit_time="Dec 21, 2026, 16:40", exit_price="21,530.25", exit_order_id="900002")
    _, draft, view = draft_of(trade_screen(cut), trade_screen(prices()), trade_screen(sizes(), headers=RIGHT))
    assert [r.value("symbol") for r in draft.rows] == [SYMBOL, SYMBOL] and view.to_check == []
    _, draft, view = draft_of(trade_screen(cut))
    assert draft.rows == [] and view.to_check == [] and any("showing all of it" in note for note in draft.asks)


def test_a_digit_the_readers_disagree_on_is_settled_by_the_arithmetic():
    one, two = trade_screen(prices()), trade_screen(prices(exit_price="21,580.25"))
    _, draft, view = draft_of((one, two), trade_screen(sizes(), headers=RIGHT))
    assert draft.rows[1].value("fill_price") == D("21530.25") and view.to_check == []


def test_the_same_trade_in_the_order_history_is_not_counted_twice():
    entry = card(1.0, symbol=SYMBOL, side="Buy", order_type="Market", qty="4", fill_price="21,500.00", commission="2",
                 status="Filled", closing_time="2026-12-21 15:58:09", order_id="900000")
    exit_ = card(1.0, symbol=SYMBOL, side="Sell", order_type="Limit", qty="4", fill_price="21,530.25", commission="2",
                 status="Filled", closing_time="2026-12-21 16:40:31", order_id="900002")
    for order in (0, 1):
        screens = [orders_screen([exit_, entry], cut_off_bottom=False), trade_screen(prices()), trade_screen(sizes(), headers=RIGHT)]
        _, draft, view = draft_of(*(screens if order == 0 else reversed(screens)))
        assert len(draft.rows) == 2 and view.to_check == []
        assert {r.value("closing_time")[-2:] for r in draft.rows} == {"09", "31"}  # the times with their seconds
        assert sum(r.value("commission") for r in draft.rows) == D(4)


def test_a_position_closed_in_two_parts_is_one_opening_order():
    first = prices(qty="1", net_pnl="+60.50 USD", commission="0.00 USD")
    second = prices(qty="3", net_pnl="+184.50 USD", commission="0.00 USD", exit_order_id="900003",
                    exit_price="21,530.75", exit_time="Dec 21, 2026, 16:45")
    _, draft, view = draft_of(trade_screen(second, first, headers=LEFT + RIGHT))
    assert sorted(told(r, "order_id", "qty") for r in draft.rows) == [("900000", D(4)), ("900002", D(1)), ("900003", D(3))]
    assert view.to_check == []


def test_trades_of_other_weeks_are_left_out_without_a_question():
    _, draft, view = draft_of(trade_screen(prices(), block(side="LONG", **OLD)), trade_screen(sizes(), headers=RIGHT))
    assert len(draft.rows) == 2 and view.to_check == [] and draft.asks == []
    assert any("closed in other weeks" in note for note in draft.about)
    _, draft, view = draft_of(trade_screen(block(side="LONG", **OLD)))
    assert draft.rows == [] and view.to_check == [] and any("No trade of this week" in note for note in draft.asks)


def test_a_trade_opened_in_an_earlier_week_opens_nothing_new():
    held = prices(entry_time="Dec 18, 2026, 15:58", qty="4", net_pnl="+238.00 USD", commission="4.00 USD")
    _, draft, view = draft_of(trade_screen(held, headers=LEFT + RIGHT))
    assert [r.value("side") for r in draft.rows] == ["sell"] and draft.rows[0].marks == [scoring.OPENED_EARLIER]
    fill = Trade(symbol=SYMBOL, side="sell", qty=D(4), fill_price=D("21530.25"), commission=D(4), pnl=D(238),
                 closing_time=datetime(2026, 12, 21, 16, 40), flags=draft.rows[0].marks)
    assert scoring.open_positions([fill]) == {} and scoring.pair_fifo([fill]) == scoring.pair_fifo([fill])
    trips = analysis.build_trips([fill])
    assert not any(trip.closed_at is None for trip in (trips[1] if isinstance(trips, tuple) else trips))


# --- pictures that contradict each other ---------------------------------------------------------------

@pytest.mark.parametrize("apart, clash", [
    (timedelta(seconds=31), False), (timedelta(hours=2), False), (timedelta(hours=5, minutes=30, seconds=20), False),
    (timedelta(minutes=34), True), (timedelta(days=1), True), (timedelta(days=19), True), (timedelta(hours=23, minutes=26), True),
])
def test_one_order_has_one_time(apart, clash):
    when = datetime(2026, 12, 2, 15, 13)
    assert trades.times_clash(when, when + apart) is clash and trades.times_clash(when + apart, when) is clash


def test_an_order_dated_twice_is_left_out_and_said_plainly():
    moved = prices(entry_time="Dec 22, 2026, 15:13", exit_time="Dec 22, 2026, 15:35")
    for screens in ([trade_screen(moved), trade_screen(prices())], [trade_screen(prices()), trade_screen(moved)]):
        _, draft, view = draft_of(*screens, trade_screen(sizes(), headers=RIGHT))
        assert draft.rows == [] and view.to_check == []
        assert any("900000 is dated" in note and "original screenshots" in note for note in draft.asks)


# --- two accounts ----------------------------------------------------------------------------------------

def balance_of(who: str, equity: str = "50,122.00") -> dict:
    screen = balance_screen(action=CLOSE_TEXT.replace("21530.25", "21530.00"), realized="+240.00 USD")
    screen["account"] = account(who, equity)
    return screen


def test_the_account_that_traded_this_week_is_used_and_the_other_can_be_picked():
    other = trade_screen(block(side="LONG", **OLD), who="Old one", equity="91,000.00")
    _, draft, view = draft_of(other, balance_of("Main"))
    assert draft.account == "Main" and draft.accounts == ["Old one", "Main"] and not draft.account_fixed
    assert len(draft.rows) == 2 and draft.equity.value == D("50122.00") and view.to_check == [] and draft.asks == []
    _, draft, _ = draft_of(other, balance_of("Main"), pick="Old one")
    assert draft.account == "Old one" and draft.rows == [] and draft.equity.value == D("91000.00")


def test_a_picture_without_a_name_goes_with_the_account_of_the_same_equity():
    nameless = trade_screen(prices(), who=None, equity="91,000.00")
    other = trade_screen(block(side="LONG", **OLD), who="Old one", equity="91,000.00")
    _, draft, _ = draft_of(other, nameless, balance_of("Main"), pick="Main")
    assert {r.value("order_id") for r in draft.rows} == {None}  # only what the Balance History of Main shows


def test_pictures_that_show_no_trading_share_one_line():
    letter = {"screen_type": "other", "headers_seen": [], "cut_off_top": False, "cut_off_bottom": False, "rows": [],
              "account": {"balance": None, "equity": None, "name": None, "confidence": {}}, "balance_rows": [],
              "trade_rows": [], "chart": NO_CHART}
    _, draft, view = draft_of(letter, letter, balance_of("Main"))
    assert view.to_check == [] and draft.asks == []
    assert sum("pictures 1 and 2" in note for note in draft.about) == 1


# --- the Balance History ----------------------------------------------------------------------------------

def test_the_p_and_l_goes_to_the_closing_order_only():
    _, draft, _ = draft_of(balance_of("Main"))
    assert [r.value("pnl") for r in draft.rows] == [None, D("240.00")]


def test_an_entry_cut_by_the_edge_is_asked_for_unless_another_picture_has_it():
    cut = balance_of("Main")
    cut["balance_rows"][0]["action"] = "Close long position for sym"
    _, draft, _ = draft_of(cut)
    assert draft.rows == [] and any("cuts a closed position off" in note for note in draft.asks)
    _, draft, view = draft_of(cut, balance_of("Main"))
    assert len(draft.rows) == 2 and draft.asks == [] and view.to_check == []


def test_a_doubtful_balance_entry_is_settled_by_its_own_arithmetic():
    good, bad = balance_of("Main"), balance_of("Main")
    bad["balance_rows"][0]["action"] = CLOSE_TEXT.replace("21530.25", "21580.00")
    _, draft, view = draft_of((good, bad))
    assert draft.rows[1].value("fill_price") == D("21530.00") and view.to_check == [] and draft.asks == []


# --- order numbers ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("a, b, same", [
    ("3973322525", "397332525", True), ("3973322525", "3973322523", False), ("3973322525", "39733225", False), ("12", "123", False),
])
def test_a_digit_lost_in_an_order_number(a, b, same):
    assert checks._digit_lost(a, b) is same and checks._digit_lost(b, a) is same


def test_an_order_saved_with_a_digit_lost_is_known_again():
    saved = Trade(symbol=SYMBOL, side="buy", qty=D(4), fill_price=D("21500"), order_id="97332525", flags=[],
                  closing_time=datetime(2026, 12, 21, 15, 58, 2))
    fields = {name: FieldResult() for name in extraction.FIELDS}
    fields.update(symbol=FieldResult(SYMBOL), side=FieldResult("buy"), qty=FieldResult(D(4)), fill_price=FieldResult(D("21500.00")),
                  closing_time=FieldResult("2026-12-21T15:58:02"), order_id=FieldResult("973322525"))
    row = extraction.RowResult(fields)
    assert checks.matches_saved(row, saved)
    fields["closing_time"] = FieldResult("2026-12-21T17:30:00")  # another order with a number like it
    assert not checks.matches_saved(row, saved)


@pytest.mark.parametrize("text", ["Dec 22, 2026, 16:03", "22 Dec 2026, 16:03", "Dec 22, 2026, 4:03 PM", "2026-12-22 16:03"])
def test_the_ways_a_phone_prints_a_time(text):
    assert extraction.normalise("entry_time", text) == "2026-12-22T16:03:00"


# --- the page and the save -----------------------------------------------------------------------------------

@pytest.fixture
def sent(site, monkeypatch):  # noqa: F811
    client, Made, _ = site
    monkeypatch.setattr(services, "today", lambda: date(2026, 12, 22))

    def send(*screens) -> int:
        with Made() as db:
            week = db.scalar(select(Week).where(Week.week_start == date(2026, 12, 21)))
            if week is None:
                week = Week(season_id=db.scalar(select(Season.id)), week_start=date(2026, 12, 21), week_end=date(2026, 12, 27))
                db.add(week)
                db.flush()
            submission = db.scalar(select(Submission).where(Submission.week_id == week.id))
            if submission is None:
                submission = Submission(player_id=2, week_id=week.id, notes="", latest_batch=1, confirmed_batch=0)
                db.add(submission)
                db.flush()
            else:
                submission.latest_batch = submission.confirmed_batch + 1
            for screen in screens:
                number = len(submission.captures) + 1
                capture = Capture(kind="image", stored_path=f"s/{number}.png", sha256=f"{number:064d}", batch=submission.latest_batch)
                for n in (1, 2):
                    capture.extractions.append(Extraction(pass_no=n, raw_json=extraction.stamped(copy.deepcopy(screen)), model="m"))
                submission.captures.append(capture)
            submission.checks = {**(submission.checks or {}), "reading": {"state": "done", "error": "", "note": "",
                                                                          "updated_at": datetime(2026, 12, 22).isoformat()}}
            db.commit()
            return submission.id
    return client, Made, send


def fields_of(html: str) -> dict:
    import re
    form = html[html.index('id="confirm-form"'):html.index("<template data-new-row>")]
    out = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', form))
    out = {k: v for k, v in out.items() if not k.endswith((".ok", ".delete"))}
    for name in ("end_equity", "start_equity"):
        found = re.search(rf'name="{name}" value="([^"]*)"', html)
        if found:
            out[name] = found.group(1)
    return out


def test_a_clean_upload_needs_one_press_and_the_next_day_adds_to_it(sent):
    client, Made, send = sent
    number = send(trade_screen(block(side="LONG", **OLD), who="Old one", equity="91,000.00"), balance_of("Main", "50,240.00"))
    html = client.get(f"/submit/{number}/confirm").text
    assert "Nothing to check" in html and "data-to-check" not in html and "is-flagged" not in html
    assert "Two accounts in these pictures" in html and "?account=Old%20one" in html
    form = fields_of(html)
    assert form["account"] == "Main" and form["start_equity"] == "50000.00"  # worked out: 50,240 less 240
    answer = client.post(f"/submit/{number}/confirm", data=form, follow_redirects=False)
    assert answer.status_code == 303, answer.text[:400]
    with Made() as db:
        saved = db.scalars(select(Trade).order_by(Trade.id)).all()
        assert [t.side for t in saved] == ["buy", "sell"] and saved[0].flags == [scoring.TIME_UNKNOWN]
        assert not any(t.needs_review for t in saved)
        assert db.scalar(select(Submission)).checks["account"] == "Main" and db.get(Player, 2).start_equity == D(50000)
        trips = analysis.build_trips(saved)
        assert all(t.held is None for t in (trips[0] if isinstance(trips, tuple) else trips))
    week = client.get("/week/2026-12-21").text
    assert "not in the pictures" in week and client.get("/breakdown").status_code == 200

    # The next day the Trade history shows that same trade with its real times and order numbers.
    again = prices(exit_price="21,530.00", qty="4", net_pnl="+240.00 USD", commission="0.00 USD")
    fresh = prices(symbol=SYMBOL, side="SHORT", entry_time="Dec 22, 2026, 10:00", entry_order_id="900010", entry_price="21,600.00",
                   exit_time="Dec 22, 2026, 10:30", exit_order_id="900011", exit_price="21,590.00", qty="2", net_pnl="+40.00 USD",
                   commission="0.00 USD")
    send(trade_screen(fresh, again, headers=LEFT + RIGHT, equity="50,280.00"),
         trade_screen(block(side="LONG", **OLD), who="Old one", equity="91,000.00"))
    html = client.get(f"/submit/{number}/confirm").text
    assert "Nothing to check" in html and "Two accounts in these pictures" not in html
    assert "your saved days come from Main" in html and "2 orders in these pictures were already saved" in html
    assert client.post(f"/submit/{number}/confirm", data=fields_of(html), follow_redirects=False).status_code == 303
    with Made() as db:
        assert [t.order_id for t in db.scalars(select(Trade).order_by(Trade.id))][2:] == ["900010", "900011"]


def test_pictures_of_another_account_than_the_saved_days_are_pointed_out(sent):
    client, _, send = sent
    number = send(balance_of("Main", "50,240.00"))
    client.post(f"/submit/{number}/confirm", data=fields_of(client.get(f"/submit/{number}/confirm").text))
    send(trade_screen(prices(entry_time="Dec 22, 2026, 10:00", exit_time="Dec 22, 2026, 10:30", qty="4", net_pnl="+238.00 USD",
                             commission="4.00 USD"), headers=LEFT + RIGHT, who="Better one", equity="99,000.00"))
    html = client.get(f"/submit/{number}/confirm").text
    assert "Your saved days come from the account Main" in html and "Nothing to check" not in html


def test_the_opening_time_can_still_be_typed(sent):
    client, Made, send = sent
    number = send(balance_of("Main", "50,240.00"))
    form = fields_of(client.get(f"/submit/{number}/confirm").text)
    name = next(k for k, v in form.items() if k == "r0.closing_time")
    client.post(f"/submit/{number}/confirm", data={**form, name: "2026-12-21 15:58:02"})
    with Made() as db:
        opened = db.scalar(select(Trade).order_by(Trade.id))
        assert opened.closing_time == datetime(2026, 12, 21, 15, 58, 2) and opened.flags == []


# --- commission entries -----------------------------------------------------------------------------------------

def with_fees(entry_action: str | None = None) -> dict:
    """The Balance History of an account that pays commission: each order has an entry of its own for it."""
    screen = balance_of("Main", "50,232.00")
    close = screen["balance_rows"][0]
    fee = {**copy.deepcopy(close), "action": "Commission for: " + close["action"], "realized_pnl": "-4.00 USD",
           "balance_before": "50,120.00", "balance_after": "50,116.00"}
    screen["balance_rows"] = [fee, close]
    if entry_action:
        screen["balance_rows"].append({**copy.deepcopy(fee), "time": "2026-12-21 15:58:02", "action": entry_action})
    return screen


def test_the_commission_of_a_close_is_not_a_second_position():
    """Its text repeats the whole close, and it became two more orders with a P&L of minus the commission."""
    _, draft, view = draft_of(with_fees())
    assert [told(r, "side", "pnl", "commission") for r in draft.rows] == [("buy", None, None), ("sell", D("236.00"), D("4.00"))]
    assert view.to_check == [] and draft.asks == []


def test_the_commission_goes_onto_the_order_a_history_picture_shows():
    exit_ = card(1.0, symbol=SYMBOL, side="Sell", order_type="Limit", qty="4", fill_price="21,530.00", status="Filled",
                 closing_time="2026-12-21 16:40:31", order_id="900002")
    screen = orders_screen([exit_], cut_off_bottom=False)
    screen["headers_seen"].remove("Commission")
    _, draft, _ = draft_of(screen, with_fees())
    assert len(draft.rows) == 1 and told(draft.rows[0], "pnl", "commission") == (D("236.00"), D("4.00"))


def test_an_entrys_commission_says_when_the_position_was_opened():
    _, draft, view = draft_of(with_fees(f"Commission for: Enter position for symbol {SYMBOL} at price 21500.00 for 4 units"))
    assert told(draft.rows[0], "commission", "closing_time") == (D("4.00"), "2026-12-21T15:58:02") and draft.rows[0].marks == []
    assert view.to_check == [] and len(draft.rows) == 2
