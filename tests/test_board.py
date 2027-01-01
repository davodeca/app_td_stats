"""The board of widgets: what one can hold, what may be done to it, whose it is, and every widget drawn
both ways (app/board.py, app/desk_pages.py, templates/_desk.html)."""
from __future__ import annotations

import re

import pytest

from app import board, main, terminal
from app.models import Board
from tests.test_desk import ask, desked, said  # noqa: F401  (a fixture)
from tests.test_memory import SAM, calls, made, site, storage  # noqa: F401  (fixtures)

WIDGET = re.compile(r'(?s)<section class="section desk-pane widget ([^"]*)" id="w-(\d+)".*?data-kind="(\w+)"')


def widgets(client, path: str = "/desk") -> list[tuple[int, str, str]]:
    """(number, kind, size) of every widget on the page."""
    return [(int(number), kind, re.search(r"size-(\w)", names).group(1)) for names, number, kind in WIDGET.findall(client.get(path).text)]


def kinds(client) -> list[str]:
    return [kind for _, kind, _ in widgets(client)]


def do(client, what: str = "", status: int = 303, **form: str):
    response = client.post("/desk/board", data={**({"do": what} if what else {}), **form}, follow_redirects=False)
    assert response.status_code == status, response.text[-600:]
    return response


# ---------------------------------------------------------------------------
# Changing a board
# ---------------------------------------------------------------------------

def test_every_ready_board_can_be_drawn():
    for name in board.LAYOUTS:
        items = board.start(name)
        assert items and [i.id for i in items] == list(range(1, len(items) + 1))
        assert all(i.size in i.spec.sizes for i in items)
        assert all(i.terminal or not slash for i, slash in zip(items, [w.endswith("/") for w in board.LAYOUTS[name][2]]))
        assert board.read([i.kept() for i in items]) == items


def test_what_is_kept_is_read_forgivingly():
    assert board.read(None) == [] and board.read("x") == [] and board.read([1, None, {"kind": "gone"}]) == []
    found = board.read([{"kind": "tape", "id": "x", "size": "huge", "look": "neon", "opt": {"rows": "999", "symbol": "nq", "evil": "1"}},
                        {"kind": "feed", "id": 1}, {"kind": "feed", "id": 9}])
    assert [(i.id, i.kind, i.size, i.look) for i in found] == [(1, "tape", "m", "panel"), (2, "feed", "m", "panel")]  # one feed is enough
    assert found[0].opt == {"symbol": "NQ"}
    assert len(board.read([{"kind": "note", "id": n} for n in range(1, 60)])) == board.MOST


def test_an_option_says_what_is_wrong_with_it():
    items = board.start("risk")
    sizer = next(i for i in items if i.kind == "sizer")
    board.choose(items, sizer.id, {"stop": "12,5", "risk": "2 %", "symbol": "mes"})
    assert (sizer.chosen["stop"], sizer.chosen["risk"], sizer.chosen["symbol"], sizer.summary) == ("12.5", "2", "MES", "MES, 12.5, 2")
    for given, words in (({"stop": "0"}, "goes from"), ({"risk": "lots"}, "is a number"), ({"risk": "NaN"}, "goes from"), ({"risk": "1e9"}, "goes from")):
        with pytest.raises(board.BoardError, match=words):
            board.choose(items, sizer.id, {"symbol": "ES", **given})
    assert sizer.chosen["symbol"] == "MES"  # nothing is kept of a form with a mistake in it
    with pytest.raises(board.BoardError):
        board.choose(items, 999, {})


def test_a_player_builds_a_board(desked):
    client, _ = desked
    assert kinds(client) == [i.kind for i in board.start("desk")]  # LARP starts from the trading desk
    added = do(client, "add", kind="goal").headers["location"]
    assert added == "/desk?edit=1#w-12" and widgets(client)[-1] == (12, "goal", "s")
    do(client, "options", id="12", o_goal="3.5", o_name="Target <b>", look="term")
    page = client.get("/desk").text
    assert "goal 3.5" in page and "Target &lt;b&gt;" in page and "<b>" not in page
    do(client, size="l", id="12")
    do(client, "up", id="12")
    assert widgets(client)[-2] == (12, "goal", "l")
    do(client, "place", id="12", to="0")
    assert kinds(client)[0] == "goal"
    do(client, "down", id="12")
    assert kinds(client)[:2] == ["cli", "goal"]
    do(client, "remove", id="12")
    assert "goal" not in kinds(client)
    do(client, "undo")
    assert "goal" in kinds(client)
    do(client, "undo")  # and back again
    assert "goal" not in kinds(client)
    do(client, "layout", layout="review")
    assert kinds(client) == [i.kind for i in board.start("review")]
    do(client, "undo")
    assert kinds(client)[0] == "cli"


def test_what_a_board_cannot_do_is_said_on_the_page(desked):
    client, _ = desked
    for form, words in (({"do": "add", "kind": "rocket"}, "There is no such widget"), ({"do": "add", "kind": "cli"}, "on your board already"),
                        ({"do": "remove", "id": "99"}, "not on your board any more"), ({"do": "options", "id": "2", "o_rows": "7"}, "pick one of the choices"),
                        ({"size": "s", "id": "1"}, "does not come in that size"), ({"do": "explode"}, "not something a board can do"), ({}, "not something a board can do"),
                        ({"do": "layout", "layout": "x"}, "not something a board can do"), ({"do": "undo"}, "nothing to undo"), ({"do": "looks", "look": "neon"}, "Pick Panel or Terminal")):
        page = client.post("/desk/board", data=form)
        assert page.status_code == 400 and words in page.text and 'role="alert"' in page.text, form
    assert kinds(client) == [i.kind for i in board.start("desk")]
    for _ in range(board.MOST - 11):
        do(client, "add", kind="note")
    assert "holds 24 widgets" in do(client, "add", status=400, kind="note").text
    assert "The board is full" in client.get("/desk?edit=1").text


def test_a_board_belongs_to_one_player(desked, made):
    client, who = desked
    do(client, "layout", layout="risk")
    who["is"] = SAM
    assert kinds(client) == [i.kind for i in board.start("desk")]
    do(client, "add", kind="note")
    do(client, "options", id="12", o_text="mine alone")
    with made() as db:
        assert {row.player_id for row in db.query(Board)} == {1, SAM.id}
    who["is"] = main.auth.Viewer(1, "Ann", True, "p1")
    page = client.get("/desk").text
    assert "mine alone" not in page and kinds(client) == [i.kind for i in board.start("risk")]
    assert client.get("/desk/widget/12").status_code == 404  # a number is looked up on the asker's own board


def test_the_board_is_there_in_every_style(desked):
    client, _ = desked
    client.cookies.clear()
    for style in ("glass", "clean"):
        client.cookies.set("tb-style", style)
        assert kinds(client) == [i.kind for i in board.start("overview")]
        page = client.get("/desk").text
        assert 'data-js="/static/desk.js' in page and "desk-strip" not in page
        assert 'href="/desk"' in client.get("/settings").text and 'class="tab-desk"' in page
    do(client, "looks", look="term")
    page = client.get("/desk").text
    assert page.count("is-term") == len([i for i in board.start("overview") if i.has_terminal]) == 10
    client.cookies.set("tb-style", "larp")  # the same board in both
    assert client.get("/desk").text.count("is-term") == 10


# ---------------------------------------------------------------------------
# The widgets
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", list(board.KINDS))
@pytest.mark.parametrize("empty", [False, True], ids=["with trades", "without"])
def test_every_widget_draws_both_ways(desked, kind, empty):
    """As a panel and as terminal output, with every choice it offers, for somebody with trades and somebody new."""
    client, who = desked
    if empty:
        who["is"] = SAM
    spec = board.KINDS[kind]
    do(client, "layout", layout="risk")
    if kind not in kinds(client):
        do(client, "add", kind=kind)
    number = str(next(n for n, k, _ in widgets(client) if k == kind))
    forms = [{}] + [{f"o_{o.key}": key} for o in spec.options for key, _ in o.choices]
    for look in ("panel", "term") if board.Item(1, kind, "m").has_terminal else ("panel",):
        for form in forms:
            do(client, "options", id=number, look=look, **form)
            page = client.get(f"/desk/widget/{number}")
            assert page.status_code == 200 and f'data-kind="{kind}"' in page.text
            words = re.sub(r"(?s)<[^>]+>", " ", page.text)
            assert not re.search(r"\bNone\b|Traceback|Decimal\(|Undefined|command not found|usage:", words), (look, form, words)
            assert ("is-term" in page.text) == (look == "term" or kind in ("watch", "cli"))
    for size in spec.sizes:
        do(client, size=size, id=number)
    assert client.get("/desk?edit=1").status_code == 200


def test_a_widget_shows_the_saved_trades(desked):
    client, _ = desked
    do(client, "add", kind="trips")
    do(client, "options", id="12", o_symbol="tsla", o_rows="24")
    one = client.get("/desk/widget/12").text
    assert one.count("<tr>") - 1 == len([line for line in ask(client, "trips tsla 24")["lines"] if "TSLA" in line["t"]]) and "TSLA" in one
    do(client, "options", id="12", o_symbol="nope")
    assert "No closed trades in NOPE yet" in client.get("/desk/widget/12").text


def test_a_widget_can_refresh_itself(desked):
    client, _ = desked
    do(client, "options", id="2", o_every="30")
    page = client.get("/desk").text
    assert re.search(r'id="w-2"[^>]*data-every="30"', page) and ">30 s<" in page
    assert 'data-every="' not in client.get("/desk?edit=1").text  # not while it is being moved about
    assert client.get("/desk/widget/2").headers["cache-control"] == "no-store"


def test_the_command_line_changes_the_board_too(desked):
    client, _ = desked
    assert "Blotter" in said(ask(client, "widgets"))
    assert ask(client, "add day map")["again"] and kinds(client)[-1] == "days"
    assert ask(client, "pin fills tsla 20")["again"] and kinds(client)[-1] == "watch"
    assert "fills tsla 20" in client.get("/desk/widget/13").text
    assert ask(client, "rm 2")["again"] and "tape" not in kinds(client)
    assert ask(client, "layout monitor")["again"] and kinds(client) == [i.kind for i in board.start("monitor")]
    for typed in ("add rocket", "rm 99", "layout moon", "pin exit", "pin nonsense"):
        answer = ask(client, typed)
        assert not answer["again"] and answer["status"], typed
    assert ask(client, "term amber")["again"] and 'data-term="amber"' in client.get("/desk").text


def test_a_widget_never_runs_a_command_that_changes_things(desked):
    client, _ = desked
    do(client, "add", kind="watch")
    for typed in ("exit", "layout risk", "rm 1", "week", "clear", "<script>alert(1)</script>"):
        do(client, "options", id="12", o_run=typed)
        page = client.get("/desk/widget/12").text
        assert len(kinds(client)) == 12 and "<script>alert" not in page and "exit 0" not in page, typed


def test_the_desk_can_be_switched_off(desked, made):
    client, who = desked
    with made() as db:
        main.control.set_app(db, db.get(main.Player, 1), {"off": ["desk"]}, {k: main.APPEARANCE[k][1] for k in main.control.LOOK_KEYS})
    who["is"] = SAM
    assert "The desk is off" in client.get("/desk").text and "data-kind" not in client.get("/desk").text
    assert client.post("/desk/board", data={"do": "add", "kind": "note"}).status_code == 403
    assert "The desk is off" in said(ask(client, "pos")) and client.get("/desk/widget/1").status_code == 404
    assert "desk-strip" not in client.get("/").text and 'href="/desk"' not in client.get("/settings").text


def test_every_terminal_has_a_name():
    assert set(main.APPEARANCE["term"][1]) == set(terminal.TERMS)
