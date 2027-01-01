"""The admin's pages for the weeks, one player and the record, and the message everyone sees on top
of the pages. The decisions about the app itself are on the Admin page (control_room.py).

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
AREAS = {"": "Everything", "players": "Players", "weeks": "Weeks", "market": "Market", "app": "App", "intro": "Films"}
FAR = 90  # the furthest a message can be set to end, in days


def banner(request: Request, shell: Optional[dict]) -> Optional[dict]:
    """The admin's message for this page, unless this device closed it. The page it is written on shows it itself."""
    if request.url.path == "/admin":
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


def looks() -> dict[str, tuple[str, ...]]:
    return {key: web.APPEARANCE[key][1] for key in control.LOOK_KEYS}


def _reached(count: int) -> str:
    return f"It went to {present.plural(count, 'device')} as an alert." if count else "No device takes these alerts, so nobody got one."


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
    return found, base["ctx"].number(found)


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
            "week": week, "number": ctx.number(week), "current": week.id == ctx.current.id,
            "open": week.id in taking, "void": ctx.rules.void(week.week_start), "own": ctx.rules.own_time(week.week_start),
            "entries": [_entry(base, p, week, index) for p in ctx.roster(week)],
            "winner": next((p for p in ctx.players if p.id == data.summary.winners[index]), None),
            "over": services.now() >= services.week_close(week), "named": ctx.rules.winner(week.week_start),
            "points": [(p, *ctx.rules.points(week.week_start, p.id)) for p in ctx.roster(week) if ctx.rules.points(week.week_start, p.id)[0]],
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


@router.post("/admin/weeks/winner")
def week_name_winner(request: Request, week: str = Form(""), player: str = Form(""), reason: str = Form(""), db: Session = Depends(web.get_db)):
    """Say who won a week that is over: a player of it, or nobody. Empty: the scores decide again."""
    person, base = _admin(request, db)
    row, number = _week(base, week)
    to = f"/admin/weeks#w-{row.week_start}"
    try:
        if not player:
            control.unname_winner(db, person, row.week_start, number)
            activity.record("admin-week-winner", request, by=person.name, week=number, winner="the scores")
            return _back(request, to, f"Week {number} goes by the scores again.")
        if services.now() < services.week_close(row):
            raise ControlError("The week is still running. Say who won once it is over.")
        who = next((p for p in base["ctx"].roster(row) if str(p.id) == player), None)
        if who is None and player != "0":
            raise ControlError("Pick someone who played that week, or nobody.")
        control.name_winner(db, person, row.week_start, number, who, reason)
    except ControlError as exc:
        return _back(request, to, error=str(exc))
    name = who.name if who else "Nobody"
    activity.record("admin-week-winner", request, by=person.name, week=number, winner=name)
    return _back(request, to, f"{name} won week {number}. Everyone can read why.")


@router.post("/admin/weeks/points")
def week_points(request: Request, week: str = Form(""), player: int = Form(0), points: str = Form(""), reason: str = Form(""),
                db: Session = Depends(web.get_db)):
    """Add points to a player's return, or take some. An empty field takes back what was given."""
    person, base = _admin(request, db)
    row, number = _week(base, week)
    to = f"/admin/weeks#w-{row.week_start}"
    try:
        who = next((p for p in base["ctx"].roster(row) if p.id == player), None)
        if who is None:
            raise ControlError("Pick someone who plays that week.")
        typed = None
        if points.strip():
            try:
                typed = extraction.parse_typed_number(points)
            except extraction.Unparseable as exc:
                raise ControlError("Type points like 1.5 or \u22122.") from exc
        value = control.give_points(db, person, row.week_start, number, who, typed, reason)
    except ControlError as exc:
        return _back(request, to, error=str(exc))
    activity.record("admin-week-points", request, by=person.name, player=who.id, name=who.name, week=number, points=str(value))
    return _back(request, to, f"{who.name} has {present.signed(value)} points from you in week {number}." if value
                 else f"{who.name} has no points from you in week {number} any more.")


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
def week_remind(request: Request, week: str = Form(""), player: int = Form(0), came: str = Form("", alias="from"),
                db: Session = Depends(web.get_db)):
    """An alert to whoever has no return in yet: one player, or everyone who is missing."""
    person, base = _admin(request, db)
    row, number = _week(base, week)
    to = "/admin" if came == "admin" else f"/admin/weeks#w-{row.week_start}"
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
def player_page(request: Request, player_id: int, week: str = "", db: Session = Depends(web.get_db)):
    _, base = _admin(request, db)
    ctx = base["ctx"]
    who = web.admin_player(db, ctx, player_id)
    played = [w for w in ctx.weeks if ctx.plays(who.id, w)]
    shown = next((w for w in played if w.week_start.isoformat() == week), played[-1] if played else None)
    sent = db.scalar(select(Submission).where(Submission.player_id == who.id, Submission.week_id == shown.id)) if shown else None
    taken = {p.accent_color: p.name for p in reversed(ctx.players) if p.id != who.id}
    return web.render(request, "admin_player.html", {
        "shell": base, "title": who.name, "note": web.take_admin_note(request), "who": who,
        "row": next(r for r in admin.roster(db, ctx) if r.player.id == who.id),
        "devices": list(db.scalars(select(SignIn).where(SignIn.player_id == who.id, SignIn.expires_at > services.now())
                                   .order_by(SignIn.last_seen_at.desc()))),
        "alerts": len(push.devices(db, who.id)), "widget": widget.current(db, who.id),
        "own": [services.READER_NAMES.get(p, p) for p in keys.saved(db, who.id)],
        "paused": str(who.id) in ctx.rules.paused, "pause_reason": ctx.rules.paused.get(str(who.id), ""),
        "weeks": [{"number": ctx.number(w), "week": w, **_entry(base, who, w, i)}
                  for i, w in reversed(list(enumerate(ctx.weeks))) if ctx.plays(who.id, w)],
        # One week of theirs, with every order and every day a link to where it is changed.
        "shown": shown, "orders": sorted(sent.trades, key=lambda t: (t.closing_time, t.id)) if sent else [],
        "days": services.player_days(db, who, shown, sent, open_for_late=True) if shown else [], "today": services.today(),
        "resting": ctx.rules.sits_out(who.id, ctx.current.week_start),
        "parts": control.PARTS, "parts_off": ctx.rules.people["off"].get(str(who.id), []), "off_for_all": ctx.rules.app["off"],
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


@router.post("/admin/players/{player_id:int}/rest")
def player_rest(request: Request, player_id: int, rest: str = Form(""), db: Session = Depends(web.get_db)):
    """Out of this week and the next ones until they are back; everything they sent stays."""
    person, who, to = _one(request, db, player_id)
    ctx = services.load_context(db)
    number = ctx.number(ctx.current)
    try:
        (control.sit_out if rest == "1" else control.play_again)(db, person, who, ctx.current.week_start, number)
    except ControlError as exc:
        return _back(request, to, error=str(exc))
    activity.record("admin-rest", request, by=person.name, player=who.id, name=who.name, rests=rest == "1")
    return _back(request, to, f"{who.name} sits out from week {number}. Everything they sent is kept." if rest == "1"
                 else f"{who.name} plays again from week {number}.")


@router.post("/admin/players/{player_id:int}/parts")
async def player_parts(request: Request, player_id: int, db: Session = Depends(web.get_db)):
    """Which parts of the app this player has. What is off for everyone stays off."""
    form = await request.form()
    person, who, to = _one(request, db, player_id)
    try:
        changed = [part for part in control.PARTS if control.set_part(db, person, who, part, part in form.getlist("on"))]
    except ControlError as exc:
        return _back(request, to, error=str(exc))
    if changed:
        activity.record("admin-parts", request, by=person.name, player=who.id, name=who.name, parts=", ".join(changed))
    return _back(request, to, f"Saved. {who.name} sees it from the next page." if changed else "Nothing changed.")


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
        ctx = services.load_context(db)
        before = control.set_start(db, person, who, Decimal(typed), reason, ctx.start_of(who) if ctx and ctx.earlier else None)
    except ControlError as exc:
        return _back(request, to, error=str(exc))
    activity.record("admin-start-balance", request, by=person.name, player=who.id, name=who.name)
    return _back(request, to, f"{who.name} starts from {Decimal(typed):,.2f}, not {before:,.2f}. Their returns follow at once.")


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
    record, now = options.history(db, area, 300), base["ctx"].rules.app
    return web.render(request, "admin_record.html", {
        "shell": base, "title": "Record", "note": web.take_admin_note(request), "area": area, "areas": AREAS, "record": record,
        "can_undo": {line.id for line in record if control.undoable(line) and all(now[key] == value for key, value in line.after.items())}, "recent": list(reversed(activity.recent)),
    })


for _path in ("void", "count", "winner", "points", "open", "shut", "remind", "clear"):
    router.get(f"/admin/weeks/{_path}")(lambda: RedirectResponse("/admin/weeks", status_code=303))
for _path in ("pause", "resume", "rest", "parts", "start", "colour", "message", "sign-out", "disconnect"):
    router.get(f"/admin/players/{{player_id:int}}/{_path}")(
        lambda player_id: RedirectResponse(f"/admin/players/{int(player_id)}", status_code=303))
router.get("/notice/seen")(lambda: RedirectResponse("/", status_code=303))
