"""The desk's routes (app/desk.py holds what they show): the page, its command line, its arrangement."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from . import desk as desks
from . import main as web
from .desk import PANES, Desk

router = APIRouter()
PANE_COOKIE, FEED_COOKIE = "tb-panes", "tb-feed"


def desk_of(request: Request, shell: Optional[dict]) -> Optional[Desk]:
    """The desk of a page drawn in the LARP style; None in every other, so they pay nothing for it."""
    viewer = web.viewer_of(request)
    if not shell or viewer is None or web.appearance_of(request)["style"] != "larp" or not web.has_part(viewer, shell, "desk"):
        return None
    if "desk" not in shell:
        shell["desk"] = Desk(shell["db"], shell, viewer)
    return shell["desk"]


def shown(request: Request) -> list[str]:
    """The panes this device shows, in its order. Only known names pass."""
    kept = request.cookies.get(PANE_COOKIE)
    if kept is None:
        return list(PANES)
    return list(dict.fromkeys(key for key in kept.split(".") if key in PANES))


def feed_on(request: Request) -> bool:
    return request.cookies.get(FEED_COOKIE) != "off"


web.templates.env.globals.update(desk_of=desk_of, feed_on=feed_on, stat_rows=desks.stat_rows, all_panes=PANES,
                                   command_words=[*desks.COMMANDS, *desks.PAGES])


def keep(request: Request, response, name: str, value: str) -> None:
    response.set_cookie(name, value, max_age=web.APPEARANCE_MAX_AGE, path="/", samesite="lax", secure=request.url.scheme == "https")


@router.get("/desk", response_class=HTMLResponse)
def desk_page(request: Request, q: str = "", db: Session = Depends(web.get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    desk = desk_of(request, base)
    answer = desks.run(desk, q) if desk and q.strip() else None
    if answer and answer.go:  # without JavaScript the command line is a plain form
        return RedirectResponse(answer.go, status_code=303)
    panes = shown(request)
    return web.render(request, "desk.html", {
        "shell": base, "title": "Desk", "desk_page": True, "panes": panes, "hidden": [k for k in PANES if k not in panes],
        "wide": desks.WIDE, "typed": q[:desks.MOST], "answer": answer,
    })


@router.post("/desk/run")
def run_command(request: Request, q: str = Form(""), db: Session = Depends(web.get_db)):
    base = web.shell(db)
    desk = desk_of(request, base)
    if desk is None:
        return JSONResponse({"lines": [{"t": "The desk is off. Pick LARP on the Appearance page.", "c": "warn"}]})
    answer = desks.run(desk, q)
    response = JSONResponse({"lines": [{"t": line.text, "c": line.tone, "h": line.href} for line in answer.lines],
                             "go": answer.go, "again": bool(answer.set)}, headers={"Cache-Control": "no-store"})
    if "feed" in answer.set:
        keep(request, response, FEED_COOKIE, answer.set["feed"])
    if "style" in answer.set:
        keep(request, response, web.APPEARANCE["style"][0], web.STYLES[0])
    return response


@router.post("/desk/arrange")
def arrange(request: Request, show: list[str] = Form(default=[]), up: str = Form(""), down: str = Form(""),
            feed: str = Form(""), reset: str = Form("")):
    """Which panes, in what order. The form sends every ticked pane, in the order it stands on the page."""
    order = list(dict.fromkeys(key for key in show if key in PANES))
    for key, step in ((up, -1), (down, 1)):
        if key in order:
            at = order.index(key)
            to = max(0, min(len(order) - 1, at + step))
            order[at], order[to] = order[to], order[at]
    response = RedirectResponse("/desk#arrange", status_code=303)
    if reset:
        response.delete_cookie(PANE_COOKIE, path="/")
        response.delete_cookie(FEED_COOKIE, path="/")
        return response
    keep(request, response, PANE_COOKIE, ".".join(order) or "none")
    keep(request, response, FEED_COOKIE, "on" if feed == "on" else "off")
    return response


@router.get("/desk/run")
@router.get("/desk/arrange")
def back_to_the_desk():
    return RedirectResponse("/desk", status_code=303)
