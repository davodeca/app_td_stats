"""Control: the admin's own page. What is going on now, and every decision about the app in one place,
each with what it is set to. A search box on top finds one by name.

What a decision means is in control.py; these routes check who is asking, read the form, log the
action and come back to the control that was used, open, with one sentence. The pages about one
week, one player, the vote, the films and the record are their own (control_pages.py,
market_pages.py, film_pages.py); Control links to them. main.py includes this router at its end.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import activity, admin, control, feedback, options, present, push, scoring, services
from . import main as web
from .config import get_settings
from .control import ControlError
from .control_pages import FAR, _admin, _back, _entry, _moment, _number, _reached, _said, looks
from .models import Trade, Week

router = APIRouter()
LOOK_AS_MINUTES = 60  # looking as a player ends by itself
SAVED = "Saved. It applies from the next page anyone opens."


def _checked(form, name: str) -> bool:
    return str(form.get(name, "")) == "1"


def _text(form, name: str) -> str:
    return str(form.get(name, ""))


# One entry per control of `app`: what its form holds, as the options it changes.
SETS = {
    "open": lambda form: {"closed": _text(form, "state") == "closed", "closed_note": _text(form, "closed_note")},
    "parts": lambda form: {"off": [key for key in control.FEATURES if key not in form.getlist("on")]},
    "look": lambda form: {"look": {key: _text(form, key) for key in control.LOOK_KEYS}, "look_all": _checked(form, "look_all")},
    "uploads": lambda form: {"uploads": _text(form, "uploads"), "uploads_note": _text(form, "uploads_note")},
    "limits": lambda form: {"pictures_max": _number(form, "pictures_max") if _text(form, "pictures_max").strip() else 0,
                            "recordings": _checked(form, "recordings")},
    "late": lambda form: {"late_days": _number(form, "late_days")},
    "corrections": lambda form: {"corrections": _text(form, "corrections")},
    "rank": lambda form: {"rank": _text(form, "rank")},
    "breakdown": lambda form: {"breakdown": _text(form, "breakdown")},
    "readers": lambda form: {
        "readers_off": [p for p in web.shared_providers() if p not in form.getlist("on")],
        "readings": {p: _number(form, f"readings_{p}") for p in web.shared_providers() if _text(form, f"readings_{p}").strip()}},
    "alerts": lambda form: {"alerts_off": [key for key in control.ALERTS if key not in form.getlist("on")],
                            "alerts_from": _number(form, "alerts_from"), "alerts_to": _number(form, "alerts_to"),
                            "closing_hours": _number(form, "closing_hours")},
}


def _to(key: str) -> str:
    return f"/control?open={key}#{key}"


@router.get("/control", response_class=HTMLResponse)
def control_page(request: Request, open: str = "", db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    settings, ctx, data = get_settings(), base["ctx"], base["data"]
    rules, now = ctx.rules, services.now()
    index = len(ctx.weeks) - 1
    up = rules.banner(now)
    return web.render(request, "control.html", {
        "shell": base, "title": "Control", "note": web.take_admin_note(request), "open": open,
        "rules": rules, "set": rules.app, "needs": rules.needs(ctx.current.week_start), "needs_words": control.needs_words,
        # Now
        "entries": [_entry(base, p, ctx.current, index) for p in ctx.roster(ctx.current)],
        "budget": services.shared_budget(db, settings, web.shared_providers()),
        "unhandled": feedback.unhandled(db),
        "up": up, "up_until": datetime.fromisoformat(up["until"]) if up and up["until"] else None,
        # People
        "people": [row for row in admin.roster(db, ctx) if row.player.id != person.id],
        # The choices
        "tones": control.TONES, "features": control.FEATURES, "parts": control.PARTS,
        "late": control.LATE_DAYS, "corrections": control.CORRECTIONS, "opens": control.BREAKDOWN, "ranks": control.RANK,
        "missing": control.MISSING, "closing": control.CLOSING_HOURS, "alerts": control.ALERTS, "alert_words": push.KINDS,
        "max_trades": control.MAX_TRADES, "max_days": control.MAX_DAYS, "max_pictures": control.MAX_PICTURES,
        "pictures_now": services.upload_settings(settings, rules).max_images_per_submission,
        "pictures_own": settings.max_images_per_submission,
        "readers": [(p, services.READER_NAMES[p], services.server_cap(p, settings), services.calls_used(db, p))
                    for p in web.shared_providers()],
        "looks": [("style", "Style", web.STYLE_NAMES), ("theme", "Theme", web.THEME_NAMES), ("accent", "Accent", web.ACCENT_NAMES)],
        "last_day": services.today() + timedelta(days=FAR), "today": services.today(), "max_notice": control.MAX_NOTICE,
        "max_reading": control.MAX_READINGS, "reset_word": admin.RESET_WORD,
        "sent": len(data.confirmed) + len(data.drafts), "changes": len(options.history(db, "", 300)),
    })


@router.post("/control/set")
async def control_set(request: Request, db: Session = Depends(web.get_db)):
    """Change one control. The form names it in `what`; only its own options are touched."""
    form = await request.form()
    person, base = _admin(request, db)
    what = _text(form, "what")
    if what not in SETS and what != "needs":
        return _back(request, "/control", error="That control does not exist.")
    before = dict(base["ctx"].rules.app)
    try:
        if what == "needs":
            after = control.set_needs(db, person, base["ctx"].current.week_start, _number(form, "trades"), _number(form, "days"),
                                      _text(form, "missing"), looks())
        else:
            after = control.set_app(db, person, SETS[what](form), looks())
    except ControlError as exc:
        return _back(request, _to(what), error=str(exc))
    if after == before:
        return _back(request, _to(what), "Nothing changed.")
    activity.record("admin-control", request, by=person.name, what=what)
    return _back(request, _to(what), SAVED)


@router.post("/control/names")
def control_names(request: Request, battle: str = Form(""), season: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    try:
        changed = control.rename(db, person, base["ctx"].battle, base["ctx"].season, battle, season)
    except ControlError as exc:
        return _back(request, _to("names"), error=str(exc))
    if changed:
        activity.record("admin-names", request, by=person.name, battle=battle[:60], season=season[:60])
    return _back(request, _to("names"), "The new names are on every page." if changed else "Nothing changed.")


@router.post("/control/notice")
def control_notice(request: Request, text: str = Form(""), tone: str = Form("note"), day: str = Form(""), at: str = Form(""),
                   alert: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    try:
        until = _moment(day, at) if day else None
        if until is not None and until > services.now() + timedelta(days=FAR + 1):
            raise ControlError(f"A message can stay up for {FAR} days at most.")
        notice = control.post_notice(db, person, text[:1000], tone, until, services.now())
    except ControlError as exc:
        return _back(request, _to("message"), error=str(exc))
    done = "The message is up" + (f" until {_said(until)}." if until else " until you take it down.")
    if alert == "1":
        others = [p for p in base["ctx"].players if p.id != person.id]
        done += f" {_reached(push.message(db, others, 'A message from ' + person.name, notice['text']))}"
    activity.record("admin-notice", request, by=person.name, notice=notice["id"], alert=alert == "1")
    return _back(request, _to("message"), done)


@router.post("/control/notice/end")
def control_notice_end(request: Request, db: Session = Depends(web.get_db)):
    person, _ = _admin(request, db)
    try:
        control.end_notice(db, person)
    except ControlError as exc:
        return _back(request, _to("message"), error=str(exc))
    activity.record("admin-notice-end", request, by=person.name)
    return _back(request, _to("message"), "The message is down.")


# ---------------------------------------------------------------------------
# Looking as a player
# ---------------------------------------------------------------------------

@router.post("/control/as-player")
def look_as_player(request: Request):
    """See the app the way a player does, with nothing sent or changed meanwhile (main.current_viewer)."""
    web.require_admin(request)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(web.AS_PLAYER, "1", max_age=LOOK_AS_MINUTES * 60, path="/", samesite="lax",
                        httponly=True, secure=request.url.scheme == "https")
    return response


@router.post("/control/as-player/stop")
def look_as_admin(request: Request):
    """Back to being the admin. For anyone else there is nothing to end: the cookie never did anything."""
    response = RedirectResponse(_to("as-player") if web.as_player(request) else "/", status_code=303)
    response.delete_cookie(web.AS_PLAYER, path="/")
    return response


# ---------------------------------------------------------------------------
# The record: put a change back
# ---------------------------------------------------------------------------

@router.post("/admin/record/undo")
def record_undo(request: Request, line: int = Form(0), db: Session = Depends(web.get_db)):
    person, _ = _admin(request, db)
    try:
        what = control.undo(db, person, line, looks())
    except ControlError as exc:
        return _back(request, "/admin/record", error=str(exc))
    activity.record("admin-undo", request, by=person.name, line=line)
    return _back(request, "/admin/record", f"Undone: {what}.")


# ---------------------------------------------------------------------------
# Every trade as a table
# ---------------------------------------------------------------------------

COLUMNS = ("player", "week", "closed", "symbol", "side", "type", "quantity", "entry", "exit", "fill", "commission", "pnl",
           "stop", "target", "order", "counts", "corrected by hand")


def cell(value) -> str:
    """One cell, never one a spreadsheet would run: text from a picture that starts like a formula gets
    an apostrophe in front."""
    if value is None:
        return ""
    if isinstance(value, str):
        return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value
    return f"{value:%Y-%m-%d %H:%M:%S}" if isinstance(value, datetime) else format(value.normalize(), "f") if hasattr(value, "normalize") else str(value)


def trades_table(db: Session, base: dict) -> str:
    ctx, book = base["ctx"], base["data"].book
    weeks: dict[int, Week] = {w.id: w for w in ctx.weeks}
    names = {p.id: p.name for p in ctx.players}
    counts = {w.id: services.counter(book, w) for w in ctx.weeks}
    out = io.StringIO()
    table = csv.writer(out, lineterminator="\r\n")
    table.writerow(COLUMNS)
    for t in db.scalars(select(Trade).where(Trade.week_id.in_(weeks)).order_by(Trade.closing_time, Trade.id)):
        week, rule = weeks[t.week_id], counts[t.week_id]
        scored = not ctx.rules.void(week.week_start) and (rule is None or rule(t))
        timed = scoring.TIME_UNKNOWN not in (t.flags or [])
        table.writerow([cell(v) for v in (
            names.get(t.player_id, ""), services.week_number(ctx.season, week), t.closing_time if timed else None, t.symbol, t.side,
            t.order_type, t.qty, t.entry_price, t.exit_price, t.fill_price, t.commission, t.pnl, t.stop_loss, t.take_profit, t.order_id,
            "yes" if scored else "no", "yes" if t.human_edited else "no")])
    return out.getvalue()


@router.get("/control/trades.csv")
def control_trades(request: Request, db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    activity.record("admin-trades-csv", request, by=person.name)
    return Response("\ufeff" + trades_table(db, base), media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="tradebattle-trades-{services.today()}.csv"', "Cache-Control": "no-store"})


for _path in ("set", "names", "notice", "notice/end", "as-player", "as-player/stop"):
    router.get(f"/control/{_path}")(lambda: RedirectResponse("/control", status_code=303))
for _path in ("", "/options", "/names", "/notice", "/notice/end"):  # where these controls were until 2027-01-01
    router.get(f"/admin/app{_path}")(lambda: RedirectResponse("/control", status_code=303))
router.get("/admin/record/undo")(lambda: RedirectResponse("/admin/record", status_code=303))
