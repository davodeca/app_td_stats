"""The desk's routes: the page of widgets, one widget on its own, the changes to a board, and the command line.

app/board.py holds the widgets and what may be done to them, app/desk.py their figures,
app/terminal.py the commands. The desk works in every style; LARP adds the strip under the top bar,
a command line on every page and a pane at the end of each tab.
"""
from __future__ import annotations

import time
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from . import board, instruments, terminal
from . import main as web
from .desk import Desk

router = APIRouter()
FEED_COOKIE = "tb-feed"


def desk_for(request: Request, shell: Optional[dict]) -> Optional[Desk]:
    """The signed-in player's desk, in any style; None where the admin has the part off."""
    viewer = web.viewer_of(request)
    if not shell or viewer is None or not web.has_part(viewer, shell, "desk"):
        return None
    if "desk" not in shell:
        first = "desk" if web.appearance_of(request)["style"] == "larp" else "overview"
        shell["desk"] = Desk(shell["db"], shell, viewer, first=first)
    return shell["desk"]


def desk_of(request: Request, shell: Optional[dict]) -> Optional[Desk]:
    """The desk around every page, which only LARP has; the other styles pay nothing for it."""
    return desk_for(request, shell) if web.appearance_of(request)["style"] == "larp" else None


def feed_on(request: Request) -> bool:
    return request.cookies.get(FEED_COOKIE) != "off"


def size_symbols(desk: Desk) -> list[tuple[str, str, bool]]:
    """(symbol, money a point, whole contracts only) for the position size: what the player trades first."""
    mine = [instruments.root(i.symbol) or i.symbol for i in desk.instruments]
    return [(name, f"{instruments.FUTURES_POINT_VALUE.get(name, instruments.point_value(name)):f}", name in instruments.FUTURES_POINT_VALUE)
            for name in dict.fromkeys([*mine, "MNQ", "NQ", "MES", "ES", "MYM", "M2K", "MGC", "GC", "MCL", "CL"])]


def module_item(kind: str, **opt: str) -> board.Item:
    """A widget that is not on a board: the pane LARP puts at the end of a tab."""
    return board.Item(0, kind, board.KINDS[kind].size, opt=opt)


web.templates.env.filters["dec"] = Decimal
web.templates.env.globals.update(
    desk_of=desk_of, desk_for=desk_for, feed_on=feed_on, stat_rows=terminal.stat_rows, command_words=[*terminal.COMMANDS, *terminal.PAGES],
    term_says=terminal.shown, term_boot=terminal.boot, sized=terminal.sized, size_symbols=size_symbols, module_item=module_item,
    widget_sizes=board.SIZES, widget_looks=board.LOOKS, main_exchanges=terminal.MAIN)


def keep(request: Request, response, name: str, value: str) -> None:
    response.set_cookie(name, value, max_age=web.APPEARANCE_MAX_AGE, path="/", samesite="lax", secure=request.url.scheme == "https")


def page(request: Request, base: dict, *, edit: bool = False, q: str = "", answer=None, error: str = "", status: int = 200) -> HTMLResponse:
    desk = desk_for(request, base)
    items = desk.items if desk else []
    have = {i.kind for i in items}
    return web.render(request, "desk.html", {
        "shell": base, "title": "Desk", "desk_page": True, "desk_cli": "cli" in have, "items": items, "edit": edit or bool(error), "error": error,
        "typed": q[:terminal.MOST], "answer": answer, "layouts": board.LAYOUTS, "full": len(items) >= board.MOST,
        "can_undo": bool(desk) and board.can_undo(base["db"], desk.player.id),
        "shelf": [(group, [(k, k.once and k.key in have) for k in board.KINDS.values() if k.group == group]) for group in board.GROUPS],
    }, status_code=status)


@router.get("/desk", response_class=HTMLResponse)
def desk_page(request: Request, q: str = "", edit: str = "", db: Session = Depends(web.get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    desk = desk_for(request, base)
    answer = terminal.run(desk, q) if desk and q.strip() and terminal.reads(q) else None
    if answer and answer.go:  # without JavaScript the command line is a plain form
        return RedirectResponse(answer.go, status_code=303)
    return page(request, base, edit=edit == "1", q=q, answer=answer)


@router.get("/desk/widget/{number}", response_class=HTMLResponse)
def one_widget(request: Request, number: int, db: Session = Depends(web.get_db)):
    """A widget drawn again, for the ones that refresh themselves (static/desk.js)."""
    base = web.shell(db)
    desk = desk_for(request, base)
    item = next((i for i in desk.items if i.id == number), None) if desk else None
    if item is None:
        raise HTTPException(404, "That widget is not on your board.")
    response = web.render(request, "widget_alone.html", {"shell": base, "desk": desk, "item": item})
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/desk/board", response_class=HTMLResponse)
async def change(request: Request, db: Session = Depends(web.get_db)):
    """One change to the player's own board. Always their own: nothing in the form says whose."""
    form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
    base = web.shell(db)
    desk = desk_for(request, base)
    if desk is None:
        raise HTTPException(403, "The desk is off.")
    items, do = list(desk.items), form.get("do", "")
    number = int(form["id"]) if form.get("id", "").isdigit() and len(form["id"]) < 9 else 0
    at = next((n for n, i in enumerate(items) if i.id == number), -1)
    spot = f"#w-{number}"
    try:
        if do == "undo":
            board.undo(db, desk.player.id)
            return RedirectResponse("/desk?edit=1", status_code=303)
        if do == "add":
            spot = f"#w-{board.add(items, form.get('kind', '')).id}"
        elif do == "remove":
            board.remove(items, number)
            spot = ""
        elif do in ("up", "down"):
            board.move(items, number, at + (1 if do == "down" else -1) if at >= 0 else 0)
        elif do == "place":
            board.move(items, number, int(form["to"]) if form.get("to", "").isdigit() and len(form["to"]) < 4 else at)
        elif do == "options":
            if "look" in form:
                board.dress(items, form["look"], number)
            board.choose(items, number, {k[2:]: v for k, v in form.items() if k.startswith("o_")})
        elif do == "looks":
            board.dress(items, form.get("look", ""))
            spot = ""
        elif do == "layout" and form.get("layout") in board.LAYOUTS:
            items, spot = board.start(form["layout"]), ""
        elif form.get("size"):
            board.resize(items, number, form["size"])
        else:
            raise board.BoardError("That is not something a board can do.")
    except board.BoardError as exc:
        return page(request, base, error=str(exc), status=400)
    board.save(db, desk.player.id, items, desk.first)
    return RedirectResponse(("/desk" if form.get("back") == "desk" else "/desk?edit=1") + spot, status_code=303)


@router.post("/desk/run")
def run_command(request: Request, q: str = Form(""), db: Session = Depends(web.get_db)):
    began = time.perf_counter()
    base = web.shell(db)
    desk = desk_for(request, base)
    if desk is None:
        return JSONResponse({"lines": [{"t": "The desk is off.", "c": "warn"}], "status": 1, "rows": 0})
    answer = terminal.run(desk, q)
    response = JSONResponse({
        "lines": [{"t": line.text, "c": line.tone, "h": line.href} for line in answer.lines],
        "go": answer.go, "again": bool(answer.set) or answer.again, "status": answer.status, "rows": answer.rows,
        "ms": round((time.perf_counter() - began) * 1000, 1)}, headers={"Cache-Control": "no-store"})
    if "feed" in answer.set:
        keep(request, response, FEED_COOKIE, answer.set["feed"])
    if "style" in answer.set:
        keep(request, response, web.APPEARANCE["style"][0], web.STYLES[0])
    if "term" in answer.set:
        keep(request, response, web.APPEARANCE["term"][0], answer.set["term"])
    return response


@router.get("/desk/run")
@router.get("/desk/board")
def back_to_the_desk():
    return RedirectResponse("/desk", status_code=303)
