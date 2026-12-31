"""The admin's pages for the app itself, the weeks, one player and the record, and the message
everyone sees on top of the pages.

What each decision means is in control.py; these routes check who is asking, read the form, log
the action and send the browser back with one sentence. main.py includes this router at its end.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import activity, admin, auth, control, extraction, keys, options, present, push, services, voting, widget
from . import main as web
from .config import get_settings
from .control import ControlError
from .models import Player, PushSubscription, SignIn, Submission, Week

router = APIRouter()
SEEN_COOKIE = "tb-notice"
AREAS = {"": "Everything", "players": "Players", "weeks": "Weeks", "market": "Market", "app": "App", "intro": "Intro"}
FAR = 90  # the furthest a message can be set to end, in days


def banner(request: Request, shell: Optional[dict]) -> Optional[dict]:
    """The admin's message for this page, unless this device closed it. The page it is written on shows it itself."""
    if request.url.path == "/admin/app":
        return None
    return shell["ctx"].rules.banner(services.now(), request.cookies.get(SEEN_COOKIE, "")) if shell else None


web.templates.env.globals.update(banner=banner)


def _admin(request: Request, db: Session) -> tuple[Player, dict]:
    viewer = web.require_admin(request)
    base = web.shell(db)
    if base is None:
        raise HTTPException(404, "The battle is not set up yet.")
    return db.get(Player, viewer.id), base


def _back(request: Request, to: str, done: str = "", error: str = "") -> RedirectResponse:
    return web.admin_note(request, to=to, **({"error": error} if error else {"done": done}))


def _moment(day: str, at: str) -> datetime:
    try:
        return datetime.combine(date.fromisoformat(day), voting.clock(at or "23:59"), tzinfo=services.app_tz())
    except (ValueError, voting.VoteError) as exc:
        raise ControlError("Pick a day and a time like 18:00.") from exc


def _said(moment: datetime) -> str:
    return f"{moment:%A} {moment.day} {moment:%B}, {moment:%H:%M}"


def _number(form, name: str) -> int:
    try:
        return int(str(form.get(name, "")).strip())
    except ValueError as exc:
        raise ControlError("Type a whole number.") from exc


# ---------------------------------------------------------------------------
# The app
# ---------------------------------------------------------------------------

def looks() -> dict[str, tuple[str, ...]]:
    return {key: web.APPEARANCE[key][1] for key in control.LOOK_KEYS}


@router.get("/admin/app", response_class=HTMLResponse)
def app_page(request: Request, db: Session = Depends(web.get_db)):
    _, base = _admin(request, db)
    settings, rules = get_settings(), base["ctx"].rules
    return web.render(request, "admin_app.html", {
        "shell": base, "title": "The app", "note": web.take_admin_note(request), "rules": rules, "set": rules.app,
        "up": (up := rules.banner(services.now())), "up_until": datetime.fromisoformat(up["until"]) if up and up["until"] else None,
        "tones": control.TONES, "features": control.FEATURES,
        "late": control.LATE_DAYS, "corrections": control.CORRECTIONS, "opens": control.BREAKDOWN,
        "readers": [(p, services.READER_NAMES[p], services.server_cap(p, settings), services.calls_used(db, p))
                    for p in web.shared_providers()],
        "looks": [("style", "Style", web.STYLE_NAMES), ("theme", "Theme", web.THEME_NAMES), ("accent", "Accent", web.ACCENT_NAMES)],
        "last_day": services.today() + timedelta(days=FAR), "today": services.today(), "max_notice": control.MAX_NOTICE,
        "max_reading": control.MAX_READINGS,
    })


@router.post("/admin/app/options")
async def app_options(request: Request, db: Session = Depends(web.get_db)):
    form = await request.form()
    person, _ = _admin(request, db)
    try:
        control.set_app(db, person, {
            "uploads": str(form.get("uploads", "")), "uploads_note": str(form.get("uploads_note", "")),
            "late_days": _number(form, "late_days"), "corrections": str(form.get("corrections", "")),
            "breakdown": str(form.get("breakdown", "")),
            "off": [key for key in control.FEATURES if key not in form.getlist("on")],
            "readings": {p: _number(form, f"readings_{p}") for p in web.shared_providers() if str(form.get(f"readings_{p}", "")).strip()},
            "alerts_from": _number(form, "alerts_from"), "alerts_to": _number(form, "alerts_to"),
            "look": {key: str(form.get(key, "")) for key in control.LOOK_KEYS},
        }, looks())
    except ControlError as exc:
        return _back(request, "/admin/app", error=str(exc))
    activity.record("admin-app", request, by=person.name)
    return _back(request, "/admin/app", "Saved. It applies from the next page anyone opens.")


@router.post("/admin/app/names")
def app_names(request: Request, battle: str = Form(""), season: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    try:
        changed = control.rename(db, person, base["ctx"].battle, base["ctx"].season, battle, season)
    except ControlError as exc:
        return _back(request, "/admin/app#names", error=str(exc))
    if changed:
        activity.record("admin-names", request, by=person.name, battle=battle[:60], season=season[:60])
    return _back(request, "/admin/app#names", "The new names are on every page." if changed else "Nothing changed.")


@router.post("/admin/app/notice")
def app_notice(request: Request, text: str = Form(""), tone: str = Form("note"), day: str = Form(""), at: str = Form(""),
               alert: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    try:
        until = _moment(day, at) if day else None
        if until is not None and until > services.now() + timedelta(days=FAR + 1):
            raise ControlError(f"A message can stay up for {FAR} days at most.")
        notice = control.post_notice(db, person, text[:1000], tone, until, services.now())
    except ControlError as exc:
        return _back(request, "/admin/app", error=str(exc))
    done = "The message is up" + (f" until {_said(until)}." if until else " until you take it down.")
    if alert == "1":
        others = [p for p in base["ctx"].players if p.id != person.id]
        done += f" {_reached(push.message(db, others, 'A message from ' + person.name, notice['text']))}"
    activity.record("admin-notice", request, by=person.name, notice=notice["id"], alert=alert == "1")
    return _back(request, "/admin/app", done)


def _reached(count: int) -> str:
    return f"It went to {present.plural(count, 'device')} as an alert." if count else "No device takes these alerts, so nobody got one."


@router.post("/admin/app/notice/end")
def app_notice_end(request: Request, db: Session = Depends(web.get_db)):
    person, _ = _admin(request, db)
    try:
        control.end_notice(db, person)
    except ControlError as exc:
        return _back(request, "/admin/app", error=str(exc))
    activity.record("admin-notice-end", request, by=person.name)
    return _back(request, "/admin/app", "The message is down.")


@router.post("/notice/seen")
def notice_seen(request: Request, notice: int = Form(0), back: str = Form("/")):
    """Close the message on this device. A new one has a new number, so it shows again."""
    response = RedirectResponse(auth.safe_next(back), status_code=303)
    response.set_cookie(SEEN_COOKIE, str(notice), max_age=180 * 86400, path="/", samesite="lax",
                        httponly=True, secure=request.url.scheme == "https")
    return response


# ---------------------------------------------------------------------------
# Weeks
# ---------------------------------------------------------------------------

def _week(base: dict, week: str) -> tuple[Week, int]:
    found = web.find_week(base, week)
    return found, services.week_number(base["ctx"].season, found)


def _entry(base: dict, person: Player, week: Week, index: int) -> dict:
    data = base["data"]
    saved = data.saved(person.id, week.id)
    return {
        "player": person, "saved": saved, "draft": data.drafts.get((person.id, week.id)),
        "return": data.summary.players[person.id].chain[index].return_pct,
        "state": "done" if saved is not None and saved.finished else "part" if saved is not None else
                 "draft" if (person.id, week.id) in data.drafts else "none",
    }


@router.get("/admin/weeks", response_class=HTMLResponse)
def weeks_page(request: Request, db: Session = Depends(web.get_db)):
    _, base = _admin(request, db)
    ctx, data = base["ctx"], base["data"]
    taking = {w.id for w in services.submittable_weeks(ctx)}
    rows = []
    for index in range(len(ctx.weeks) - 1, -1, -1):
        week = ctx.weeks[index]
        rows.append({
            "week": week, "number": services.week_number(ctx.season, week), "current": week.id == ctx.current.id,
            "open": week.id in taking, "void": ctx.rules.void(week.week_start), "own": ctx.rules.own_time(week.week_start),
            "entries": [_entry(base, p, week, index) for p in ctx.roster(week)],
            "winner": next((p for p in ctx.players if p.id == data.summary.winners[index]), None),
        })
    now = services.now().astimezone(services.app_tz())
    return web.render(request, "admin_weeks.html", {
        "shell": base, "title": "Weeks", "note": web.take_admin_note(request), "rows": rows,
        "today": services.today(), "tomorrow": services.today() + timedelta(days=1), "now": now,
        "last_day": services.today() + timedelta(days=59), "record": options.history(db, "weeks", 40),
    })


@router.post("/admin/weeks/void")
def week_void(request: Request, week: str = Form(""), reason: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    row, number = _week(base, week)
    try:
        control.void_week(db, person, row.week_start, number, reason)
    except ControlError as exc:
        return _back(request, f"/admin/weeks#w-{row.week_start}", error=str(exc))
    activity.record("admin-week-void", request, by=person.name, week=number)
    return _back(request, f"/admin/weeks#w-{row.week_start}", f"Week {number} does not count. Its trades stay, and so does each balance.")


@router.post("/admin/weeks/count")
def week_count(request: Request, week: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    row, number = _week(base, week)
    try:
        control.count_week(db, person, row.week_start, number)
    except ControlError as exc:
        return _back(request, f"/admin/weeks#w-{row.week_start}", error=str(exc))
    activity.record("admin-week-count", request, by=person.name, week=number)
    return _back(request, f"/admin/weeks#w-{row.week_start}", f"Week {number} counts again.")


@router.post("/admin/weeks/open")
def week_open(request: Request, week: str = Form(""), day: str = Form(""), at: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    row, number = _week(base, week)
    try:
        if row.id == base["ctx"].current.id:
            raise ControlError("This week is open anyway.")
        until = _moment(day, at)
        control.open_week(db, person, row.week_start, number, until, services.now())
    except ControlError as exc:
        return _back(request, f"/admin/weeks#w-{row.week_start}", error=str(exc))
    activity.record("admin-week-open", request, by=person.name, week=number, until=until.isoformat())
    return _back(request, f"/admin/weeks#w-{row.week_start}", f"Week {number} takes days until {_said(until)}.")


@router.post("/admin/weeks/shut")
def week_shut(request: Request, week: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    row, number = _week(base, week)
    try:
        control.shut_week(db, person, row.week_start, number)
    except ControlError as exc:
        return _back(request, f"/admin/weeks#w-{row.week_start}", error=str(exc))
    activity.record("admin-week-shut", request, by=person.name, week=number)
    return _back(request, f"/admin/weeks#w-{row.week_start}", f"Week {number} follows the general rule again.")


@router.post("/admin/weeks/remind")
def week_remind(request: Request, week: str = Form(""), player: int = Form(0), db: Session = Depends(web.get_db)):
    """An alert to whoever has no return in yet: one player, or everyone who is missing."""
    person, base = _admin(request, db)
    row, number = _week(base, week)
    to = f"/admin/weeks#w-{row.week_start}"
    ctx = base["ctx"]
    if row not in services.submittable_weeks(ctx):
        return _back(request, to, error=f"Week {number} is closed, so there is nothing they could send.")
    missing = [p for p in ctx.roster(row) if not p.view_only and (p.id, row.id) not in base["data"].confirmed and player in (0, p.id)]
    if not missing:
        return _back(request, to, error="Nobody is missing in that week.")
    sent = push.message(db, missing, f"Week {number} waits for you", f"{person.name} asks you to send your days.",
                        "/submit" if row.id == ctx.current.id else f"/submit?week={row.week_start}", f"remind-{row.id}")
    names = present.names(missing)
    activity.record("admin-remind", request, by=person.name, week=number, players=names, devices=sent)
    return _back(request, to, f"{names}: reminded on {present.plural(sent, 'device')}." if sent else "",
                 error="" if sent else f"{names}: no device takes alerts, so nothing was sent.")


@router.post("/admin/weeks/clear")
def week_clear(request: Request, week: str = Form(""), player: int = Form(0), confirm: str = Form(""), reason: str = Form(""),
               db: Session = Depends(web.get_db)):
    """Take one player's week out: every order is written down first, and the pictures stay in their library."""
    person, base = _admin(request, db)
    row, number = _week(base, week)
    to = f"/admin/weeks#w-{row.week_start}"
    whose = web.admin_player(db, base["ctx"], player)
    if web.jobs.busy():
        return _back(request, to, error="Nothing was cleared: pictures are being read. Try again in a minute.")
    if " ".join(confirm.split()).casefold() != whose.name.casefold():
        return _back(request, to, error=f"Nothing was cleared: type {whose.name} to confirm.")
    submission = db.scalar(select(Submission).where(Submission.player_id == whose.id, Submission.week_id == row.id))
    if submission is None:
        return _back(request, to, error=f"{whose.name} has sent nothing for week {number}.")
    count = services.clear_week(db, submission, person)
    options.log(db, person, "weeks", f"{whose.name}'s week {number} is cleared ({present.plural(count, 'order')})",
                {"player": whose.id, "week": row.week_start.isoformat()}, None, reason)
    db.commit()
    activity.record("admin-week-clear", request, by=person.name, player=whose.id, name=whose.name, week=number, orders=count)
    return _back(request, to, f"{whose.name}'s week {number} is empty. The orders are in the list of changes, the pictures in the library.")


# ---------------------------------------------------------------------------
# One player
# ---------------------------------------------------------------------------

@router.get("/admin/players/{player_id:int}", response_class=HTMLResponse)
def player_page(request: Request, player_id: int, db: Session = Depends(web.get_db)):
    _, base = _admin(request, db)
    ctx = base["ctx"]
    who = web.admin_player(db, ctx, player_id)
    taken = {p.accent_color: p.name for p in reversed(ctx.players) if p.id != who.id}
    return web.render(request, "admin_player.html", {
        "shell": base, "title": who.name, "note": web.take_admin_note(request), "who": who,
        "row": next(r for r in admin.roster(db, ctx) if r.player.id == who.id),
        "devices": list(db.scalars(select(SignIn).where(SignIn.player_id == who.id, SignIn.expires_at > services.now())
                                   .order_by(SignIn.last_seen_at.desc()))),
        "alerts": len(push.devices(db, who.id)), "widget": widget.current(db, who.id),
        "own": [services.READER_NAMES.get(p, p) for p in keys.saved(db, who.id)],
        "paused": str(who.id) in ctx.rules.paused, "pause_reason": ctx.rules.paused.get(str(who.id), ""),
        "weeks": [{"number": services.week_number(ctx.season, w), "week": w, **_entry(base, who, w, i)}
                  for i, w in reversed(list(enumerate(ctx.weeks))) if ctx.plays(who.id, w)],
        "colours": [(token, taken.get(token, "")) for token in present.PLAYER_TOKENS],
        "record": [line for line in options.history(db, "players", 200)
                   if who.id in ((line.before or {}).get("player"), (line.after or {}).get("player"))],
    })


def _one(request: Request, db: Session, player_id: int) -> tuple[Player, Player, str]:
    person, base = _admin(request, db)
    return person, web.admin_player(db, base["ctx"], player_id), f"/admin/players/{player_id}"


@router.post("/admin/players/{player_id:int}/pause")
def player_pause(request: Request, player_id: int, reason: str = Form(""), db: Session = Depends(web.get_db)):
    person, who, to = _one(request, db, player_id)
    try:
        control.pause_player(db, person, who, reason)
    except ControlError as exc:
        return _back(request, to, error=str(exc))
    activity.record("admin-pause", request, by=person.name, player=who.id, name=who.name)
    return _back(request, to, f"{who.name} can look at everything, but nothing they send is taken.")


@router.post("/admin/players/{player_id:int}/resume")
def player_resume(request: Request, player_id: int, db: Session = Depends(web.get_db)):
    person, who, to = _one(request, db, player_id)
    try:
        control.resume_player(db, person, who)
    except ControlError as exc:
        return _back(request, to, error=str(exc))
    activity.record("admin-resume", request, by=person.name, player=who.id, name=who.name)
    return _back(request, to, f"{who.name} can send again.")


@router.post("/admin/players/{player_id:int}/start")
def player_start(request: Request, player_id: int, balance: str = Form(""), reason: str = Form(""), db: Session = Depends(web.get_db)):
    person, who, to = _one(request, db, player_id)
    try:
        try:
            typed = extraction.parse_typed_number(balance)
        except extraction.Unparseable:
            typed = None
        if typed is None:
            raise ControlError("Type the balance as a number, for example 50000.")
        before = control.set_start(db, person, who, Decimal(typed), reason)
    except ControlError as exc:
        return _back(request, to, error=str(exc))
    activity.record("admin-start-balance", request, by=person.name, player=who.id, name=who.name)
    return _back(request, to, f"{who.name} starts from {who.start_equity:,.2f}, not {before:,.2f}. Their returns follow at once.")


@router.post("/admin/players/{player_id:int}/colour")
def player_colour(request: Request, player_id: int, colour: str = Form(""), db: Session = Depends(web.get_db)):
    person, who, to = _one(request, db, player_id)
    try:
        control.set_colour(db, person, who, colour, present.PLAYER_TOKENS)
    except ControlError as exc:
        return _back(request, to, error=str(exc))
    activity.record("admin-colour", request, by=person.name, player=who.id, name=who.name, colour=colour)
    return _back(request, to, f"{who.name} has that colour on every page.")


@router.post("/admin/players/{player_id:int}/message")
def player_message(request: Request, player_id: int, text: str = Form(""), db: Session = Depends(web.get_db)):
    person, who, to = _one(request, db, player_id)
    text = control.clean(text, 200)
    if not text:
        return _back(request, to, error="Write the message first.")
    sent = push.message(db, [who], f"{person.name} says", text)
    activity.record("admin-message", request, by=person.name, player=who.id, name=who.name, devices=sent)
    if not sent:
        return _back(request, to, error=f"Nothing was sent: no device of {who.name} takes messages.")
    return _back(request, to, f"Sent to {present.plural(sent, 'device')} of {who.name}.")


@router.post("/admin/players/{player_id:int}/sign-out")
def player_sign_out(request: Request, player_id: int, db: Session = Depends(web.get_db)):
    person, who, to = _one(request, db, player_id)
    if who.id == person.id:
        return _back(request, to, error="That would sign you out here too. Use Sign out on the You page.")
    count = auth.sign_out_everywhere(db, who.id)
    options.log(db, person, "players", f"{who.name} is signed out everywhere", {"player": who.id})
    db.commit()
    activity.record("admin-sign-out", request, by=person.name, player=who.id, name=who.name, devices=count)
    return _back(request, to, f"{who.name} is signed out on {present.plural(count, 'device')}. Their passcode still works.")


DISCONNECT = {"widget": "home-screen widget", "alerts": "alerts", "keys": "own AI keys"}


@router.post("/admin/players/{player_id:int}/disconnect")
def player_disconnect(request: Request, player_id: int, what: str = Form(""), db: Session = Depends(web.get_db)):
    """For a lost phone: its widget, its alerts, or the keys the player saved."""
    person, who, to = _one(request, db, player_id)
    if what == "widget":
        widget.revoke(db, who.id)
    elif what == "alerts":
        for row in push.devices(db, who.id):
            db.delete(row)
    elif what == "keys":
        for provider in list(keys.saved(db, who.id)):
            keys.remove(db, who.id, provider)
    else:
        return _back(request, to, error="That choice is not on the list.")
    options.log(db, person, "players", f"{who.name}'s {DISCONNECT[what]} are disconnected" if what != "widget"
                else f"{who.name}'s {DISCONNECT[what]} is disconnected", {"player": who.id})
    db.commit()
    activity.record("admin-disconnect", request, by=person.name, player=who.id, name=who.name, what=what)
    return _back(request, to, f"Done. {who.name} can set {'it' if what == 'widget' else 'them'} up again from the You page.")


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------

@router.get("/admin/record", response_class=HTMLResponse)
def record_page(request: Request, area: str = "", db: Session = Depends(web.get_db)):
    _, base = _admin(request, db)
    area = area if area in AREAS else ""
    return web.render(request, "admin_record.html", {
        "shell": base, "title": "Record", "note": {}, "area": area, "areas": AREAS,
        "record": options.history(db, area, 300), "recent": list(reversed(activity.recent)),
    })


for _path in ("app/options", "app/names", "app/notice", "app/notice/end"):
    router.get(f"/admin/{_path}")(lambda: RedirectResponse("/admin/app", status_code=303))
for _path in ("void", "count", "open", "shut", "remind", "clear"):
    router.get(f"/admin/weeks/{_path}")(lambda: RedirectResponse("/admin/weeks", status_code=303))
for _path in ("pause", "resume", "start", "colour", "message", "sign-out", "disconnect"):
    router.get(f"/admin/players/{{player_id:int}}/{_path}")(
        lambda player_id: RedirectResponse(f"/admin/players/{int(player_id)}", status_code=303))
router.get("/notice/seen")(lambda: RedirectResponse("/", status_code=303))
