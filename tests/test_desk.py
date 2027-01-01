"""The desk: the clocks, the figures, every command and LARP's own pane on each page.
The widgets and what may be done to a board are in tests/test_board.py.

The orders are the recorded History pictures, saved through the real upload and confirm code.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app import changes, desk, main, terminal, widget
from app.models import Player, Trade
from tests.test_challenge import SOFIA, trade
from tests.test_daily import confirm, upload
from tests.test_memory import SAM, calls, made, site, storage  # noqa: F401  (fixtures)

D = Decimal
UTC = ZoneInfo("UTC")


def clock(now: datetime, key: str, zone: str = "Europe/Sofia") -> desk.Clock:
    return next(c for c in desk.clocks(now, zone) if c.exchange.key == key)


def ledger_of(trades):
    from app.challenge import ledger
    return ledger([fill for pair in trades for fill in pair], [], SOFIA)


@pytest.fixture
def desked(site, made, storage):
    """Ann's site in LARP, with a saved week."""
    client, who = site
    with made() as db:
        confirm(db, upload(db, storage, "history_1", "account_summary"), equity="100244.00")
    client.cookies.set("tb-style", "larp")
    return client, who


def ask(client, q: str) -> dict:
    response = client.post("/desk/run", data={"q": q})
    assert response.status_code == 200, q
    return response.json()


def said(answer: dict) -> str:
    return "\n".join(line["t"] for line in answer["lines"])


# ---------------------------------------------------------------------------
# The clocks
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("now, key, is_open, left", [
    (datetime(2026, 12, 29, 15, 0, tzinfo=UTC), "NYSE", True, "6h 00m"),      # Tuesday 10:00 in New York
    (datetime(2026, 12, 29, 22, 0, tzinfo=UTC), "NYSE", False, "16h 30m"),
    (datetime(2027, 1, 1, 22, 0, tzinfo=UTC), "NYSE", False, "2d 16h"),       # Friday evening to Monday
    (datetime(2026, 12, 29, 15, 0, tzinfo=UTC), "CME", True, "7h 00m"),       # Globex shuts at 16:00 Chicago
    (datetime(2026, 12, 29, 22, 30, tzinfo=UTC), "CME", False, "30m"),        # and opens again an hour later
    (datetime(2027, 1, 1, 22, 30, tzinfo=UTC), "CME", False, "2d 0h"),        # but not on a Friday
    (datetime(2027, 1, 3, 23, 30, tzinfo=UTC), "CME", True, "22h 30m"),       # open on Sunday evening
    (datetime(2026, 12, 29, 3, 0, tzinfo=UTC), "TSE", False, "30m"),          # lunch in Tokyo
    (datetime(2026, 7, 1, 14, 0, tzinfo=UTC), "NYSE", True, "6h 00m"),        # summer time moves it
])
def test_an_exchange_is_open_when_its_hours_say_so(now, key, is_open, left):
    c = clock(now, key)
    assert (c.open, c.left) == (is_open, left)


def test_the_day_strip_is_on_the_players_clock():
    c = clock(datetime(2026, 12, 29, 15, 0, tzinfo=UTC), "NYSE")
    assert c.spans == [(16.5 * 60, 6.5 * 60)]  # 09:30 in New York is 16:30 in Sofia
    assert sum(w for _, w in clock(datetime(2026, 12, 29, 15, 0, tzinfo=UTC), "CME").spans) == 23 * 60


# ---------------------------------------------------------------------------
# The figures
# ---------------------------------------------------------------------------

def test_the_statistics_of_a_few_trades():
    f = desk.figures(ledger_of([trade(1, 300), trade(2, -100), trade(3, -200), trade(4, 400)]).legs)
    assert (f.count, f.wins, f.net, f.expectancy) == (4, 2, D(400), D(100))
    assert f.payoff == D(350) / D(150) and f.factor == D(700) / D(300)
    assert f.drawdown == 300 and f.losing_run == 2 and f.recovery == D(400) / D(300)
    assert f.var95 is None  # four trades say nothing about the worst one in twenty
    many = desk.figures(ledger_of([trade(1 + i, 100 - i * 10) for i in range(20)]).legs)
    assert many.var95 == -90
    assert desk.figures([]) is None


def test_a_ratio_without_a_loss_is_not_made_up():
    f = desk.figures(ledger_of([trade(1, 300)]).legs)
    assert f.payoff is None and f.factor is None and f.deviation is None and f.recovery is None
    assert ("Profit factor", "needs a win and a loss") in terminal.stat_rows(f)


@pytest.mark.parametrize("symbol, price, tick, places", [
    ("MNQH2027", "21014.25", "0.25", 2), ("6EH2027", "1.0512", "0.00005", 5), ("BTCUSD", "97500", "0.5", 1),
    ("AAPL", "231.4", "0.01", 2), ("EURUSD", "1.05", "0.00005", 5), ("ZNH2027", "110.5", "0.015625", 6),
])
def test_the_feed_moves_in_the_instruments_own_steps(symbol, price, tick, places):
    found = desk.tick_of(symbol, D(price))
    assert found == D(tick)
    assert desk.Instrument(symbol, D(price), found, D(1), datetime(2026, 12, 1)).places == places


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

def test_every_command_answers(desked):
    client, _ = desked
    listed = said(ask(client, "help"))
    for name, command in terminal.COMMANDS.items():
        assert name in listed and command.about in listed, name
        assert said(ask(client, f"help {name}")).startswith("usage: " + command.usage) or command.usage in said(ask(client, f"help {name}")), name
        if name == "exit":  # the last word: tested on its own below
            continue
        answer = ask(client, name)
        assert answer["lines"] or answer["go"] or name == "clear", name
        assert answer["status"] in (0, 1, 2) and answer["ms"] >= 0, name
        assert not re.search(r"\bNone\b|Traceback|Decimal\(|Undefined", said(answer)), name
    for name, path in terminal.PAGES.items():
        assert ask(client, name)["go"] == path and ask(client, f"go {name}")["go"] == path
        assert client.get(path).status_code == 200, path


def test_the_answers_are_the_saved_orders(desked, made):
    client, _ = desked
    with made() as db:
        fills = db.query(Trade).order_by(Trade.closing_time.desc(), Trade.id.desc()).all()
        tsla = sum("TSLA" in f.symbol for f in fills)
        order = next(f for f in fills if f.order_id)
    everything = ask(client, "fills 40")["lines"]
    assert len(everything) == len(fills) + 1 and everything[1]["h"] == f"/orders/{fills[0].id}"
    assert len(ask(client, "fills tsla 40")["lines"]) == tsla + 1 == len(ask(client, "f 40 TSLA")["lines"])
    assert ask(client, f"order {order.order_id}")["go"] == f"/orders/{order.id}"
    assert "no" in said(ask(client, "order 999999999999")).lower() or "None of" in said(ask(client, "order 999999999999"))
    assert next(line["h"] for line in ask(client, "find tsla")["lines"] if line["h"]).startswith("/pictures/")
    assert "reconciled" in said(ask(client, "log 40"))
    with made() as db:  # an order changed by hand is an event too
        trade = db.query(Trade).filter(Trade.order_id == order.order_id).one()
        changes.note(db, player_id=1, week_id=trade.submission.week_id, kind="edited", label="AAPL, 2 to 3", by=None, trade_id=trade.id)
        db.commit()
    assert "AAPL, 2 to 3" in said(ask(client, "log 40")) and client.get("/desk").status_code == 200


def test_what_is_not_a_command_is_said_plainly(desked):
    client, _ = desked
    assert "Did you mean fills?" in said(ask(client, "filz"))
    assert ask(client, "   ")["lines"] == []
    wrong = ask(client, "<script>alert(1)</script>")
    assert "<script>alert(1)</script>: command not found" in said(wrong) and wrong["status"] == 127  # text, never markup
    page = client.get("/desk", params={"q": "<script>alert(1)</script>"}).text
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page
    assert ask(client, "fills " + "9" * 5000)["lines"]
    assert ask(client, "go nowhere")["go"] == ""
    assert "topstep" in said(ask(client, "firm topstep")).lower()
    assert "no rules on file" in said(ask(client, f"firm {main.challenge_pages.rulebook.listed()[0].name}")).lower()


def test_the_command_line_works_without_javascript(desked):
    client, _ = desked
    assert "EXCHANGE" in client.get("/desk?q=clock").text
    there = client.get("/desk?q=week", follow_redirects=False)
    assert there.status_code == 303 and there.headers["location"] == "/"
    before = re.findall(r'data-kind="(\w+)"', client.get("/desk").text)
    for typed in ("layout risk", "rm 1", "add note", "exit", "feed off"):  # a link never changes anything
        assert client.get("/desk", params={"q": typed}).status_code == 200
    assert re.findall(r'data-kind="(\w+)"', client.get("/desk").text) == before and client.cookies.get("tb-feed") is None


def test_leaving_and_the_feed_are_this_devices_choices(desked):
    client, _ = desked
    assert ask(client, "feed off")["again"] and client.cookies.get("tb-feed") == "off"
    assert 'data-feed="off"' in client.get("/desk").text
    assert ask(client, "exit")["again"]
    page = client.get("/").text
    assert "desk-strip" not in page and "desk.js" not in page
    assert client.cookies.get("tb-style", domain="testserver.local") == "glass" and "data-board" in client.get("/desk").text  # the board stays


def test_a_player_only_sees_their_own_desk(desked):
    client, who = desked
    who["is"] = SAM
    assert "No fills" in said(ask(client, "fills")) and "No picture" in said(ask(client, "find tsla"))
    assert "Nothing yet" in said(ask(client, "log"))
    assert "TSLA" in client.get("/").text  # the week's saved fills are everyone's to see


# ---------------------------------------------------------------------------
# The pages
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path, panes", [
    ("/", ["battle", "sessions"]), ("/submit", ["log"]), ("/challenges", ["risk", "calendar"]), ("/breakdown", ["stats", "hours"]),
    ("/settings", ["system", "log"]), ("/pictures", ["system", "log"]), ("/history", ["battle"]), ("/appearance", []),
])
def test_each_tab_carries_the_panes_that_belong_to_it(desked, path, panes):
    client, _ = desked
    page = client.get(path).text
    assert "desk-strip" in page and "data-cli" in page and "/static/desk.js" in page
    assert re.findall(r'data-kind="(\w+)"', page)[:len(panes)] == panes
    if not panes:
        assert "desk-pane" not in page


def test_the_other_styles_pay_nothing_for_it(site):
    client, _ = site
    for style in ("clean", "glass"):
        client.cookies.set("tb-style", style)
        page = client.get("/").text
        for part in ("desk-strip", "data-cli", "desk.js", "desk-pane"):
            assert part not in page
        assert 'class="list to-desk"' in page  # one link, for a phone


def test_an_empty_desk_says_what_it_waits_for(site):
    client, _ = site
    client.cookies.set("tb-style", "larp")
    page = client.get("/desk").text
    for words in ("No fills yet", "Every saved order is closed", "No limits to watch", "The figures start", "The log starts", "needs one saved order"):
        assert words in page
    assert ">None<" not in page


def test_the_simulated_market_says_so_and_asks_nothing(desked):
    client, _ = desked
    page = client.get("/desk").text
    assert re.search(r'data-kind="feed".*?chip-sim">SIM<', page, re.S) and "practice orders are never saved" in page
    script = (main.STATIC_DIR / "desk.js").read_text(encoding="utf-8")
    market = script[script.index("function Market("):script.index("function setUp()")]
    assert "fetch" not in market and "XMLHttpRequest" not in market


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_the_simulated_market_behaves_like_one():
    done = subprocess.run(["node", str(main.BASE_DIR / "tests" / "js" / "desk_market.js"), str(main.STATIC_DIR / "desk.js")],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


# ---------------------------------------------------------------------------
# The phone's widgets read the same desk
# ---------------------------------------------------------------------------

def test_an_exchange_says_when_it_next_opens_and_closes():
    nyse = next(e for e in desk.EXCHANGES if e.key == "NYSE")
    is_open, ahead = desk.next_changes(nyse, datetime(2026, 12, 29, 15, 0, tzinfo=UTC))  # Tuesday 10:00 in New York
    assert is_open and [m.astimezone(UTC).strftime("%d %H:%M") for m in ahead] == ["29 21:00", "30 14:30", "30 21:00", "31 14:30"]
    is_open, ahead = desk.next_changes(nyse, datetime(2027, 1, 2, 12, 0, tzinfo=UTC))  # a Saturday
    assert not is_open and ahead[0].astimezone(UTC).strftime("%d %H:%M") == "04 14:30" and len(ahead) == 4
    for exchange in desk.EXCHANGES:  # the same answer as the site's own clock
        now = datetime(2026, 12, 29, 2, 40, tzinfo=UTC)
        clock = next(c for c in desk.clocks(now, "Europe/Sofia") if c.exchange is exchange)
        assert (clock.open, clock.until) == (desk.next_changes(exchange, now)[0], desk.next_changes(exchange, now)[1][0]), exchange.key


def test_the_phone_gets_the_players_own_desk_without_money(desked, made, monkeypatch):
    client, _ = desked
    monkeypatch.setattr(main, "new_session", made)
    with made() as db:
        keys = {name: widget.create(db, number) for name, number in (("ann", 1), ("sam", 2))}

    def read(name):
        answer = client.get("/widget.json", headers={"Authorization": f"Bearer {keys[name]}"})
        assert answer.status_code == 200
        return answer.json()

    body = read("ann")
    mine = body["desk"]
    assert [f["symbol"] for f in mine["fills"]] == [p for p in re.findall(r">(AAPL|TSLA|MSFT)</a>", client.get("/desk").text)][:len(mine["fills"])]
    assert set(mine["fills"][0]) == {"at", "side", "qty", "symbol", "price"} and mine["fills"][0]["side"] in ("buy", "sell")
    assert f"{mine['won_pct'] * mine['trades'] // 100} of {mine['trades']}" in said(ask(client, "stats"))  # the same figures
    assert {d["state"] for d in mine["days"]} <= {"done", "busy", "open", "missing", "missed", "upcoming", "rest"} and len(mine["days"]) >= 5
    assert [s["key"] for s in mine["sessions"]] == [e.key for e in desk.EXCHANGES] and all(len(s["changes"]) == 4 for s in mine["sessions"])
    source = main.BASE_DIR / "android/app/src/main/java/com/tradebattle/app/WidgetStore.kt"
    if source.exists():  # every field the Android app reads is sent
        parser = source.read_text(encoding="utf-8").split("fun parseDesk", 1)[1].split("\n)\n", 1)[0]
        reads = set(re.findall(r'(?:get\w+|isNull)\("(\w+)"', parser))
        assert {"days", "fills", "sessions", "changes", "won_pct"} <= reads
        assert reads <= set(mine) | set(mine["days"][0]) | set(mine["fills"][0]) | set(mine["sessions"][0])
    for amount in ("100244", "100,244", "369.00", "244.00", "pnl", "equity"):
        assert amount not in json.dumps(mine)
    assert read("sam")["desk"]["fills"] == [] and read("sam")["desk"]["won_pct"] is None
    with made() as db:
        main.control.set_app(db, db.get(main.Player, 1), {"off": ["desk"]}, {k: main.APPEARANCE[k][1] for k in main.control.LOOK_KEYS})
    assert "desk" not in read("sam") and "desk" in read("ann")  # the admin keeps every part
