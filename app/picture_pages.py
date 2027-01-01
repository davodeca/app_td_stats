"""The pages of the picture memory, and of one saved order.

/pictures finds any picture a player ever sent; /pictures/<id> shows what is on it, its history and
the orders it backs up. /orders/<id> is the other end: one saved order with its pictures and every
change made to it, and the place to correct it while its week is open.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import challenge_pages, changes, control, edits, memory, present, services
from . import main as web
from .db import get_db
from .models import DayRecord, Player, StoredPicture, Submission, Trade, TradeChange, Week
from .storage import Storage, StorageError

router = APIRouter()
web.templates.env.globals.update(screens=memory.SCREENS, picture_states=memory.STATES)

PUT_AWAY = web.PUT_AWAY
KEEP = {"Cache-Control": "private, max-age=31536000, immutable"}  # a stored picture never changes
EVENTS = {"sent": "Sent", "saved": "Saved with the day", "aside": "Set aside", "used": "Used again"}


def _owner(request: Request, player_id: int) -> bool:
    viewer = web.viewer_of(request)
    return bool(viewer and viewer.may_act_for(player_id))


def _writes(request: Request, player_id: int) -> Player:
    """The signed-in player, when they may change this player's things."""
    web.require_owner(request, player_id)
    viewer = web.viewer_of(request)
    if viewer.view_only:
        raise HTTPException(403, "You are watching this battle, so you cannot change anything in it.")
    return viewer


def picture_for(request: Request, db: Session, picture_id: int, change: bool = False) -> memory.Item:
    """A picture this viewer may see: their own, or one that backs up saved orders."""
    picture = db.get(StoredPicture, picture_id)
    if picture is None:
        raise HTTPException(404, "That picture does not exist.")
    if change:
        _writes(request, picture.player_id)
    whole = db.get(StoredPicture, picture.parent_id) if picture.parent_id else picture
    item = memory.items(db, [picture])[0]
    if not memory.in_view(memory.items(db, [whole])[0], control.rules(db).first):
        raise HTTPException(404, PUT_AWAY)
    if not _owner(request, picture.player_id):
        if item.state != "saved" and memory.items(db, [whole])[0].state != "saved":
            raise HTTPException(403, "Only its player can see this picture until its day is saved.")
    return item


def _date(value: str) -> Optional[date]:
    return web.picked_day(value)


@router.get("/pictures")
def library(request: Request, tasks: BackgroundTasks, player: str = "", q: str = "", screen: str = "", symbol: str = "",
            state: str = "", session: str = "", since: str = "", until: str = "", page: int = 1, note: str = "",
            db: Session = Depends(get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    viewer = web.viewer_of(request)
    whose = db.get(Player, int(player)) if player.isdigit() else db.get(Player, viewer.id)
    if whose is None:
        raise HTTPException(404, "There is no such player.")
    mine = _owner(request, whose.id)
    want = memory.Search(q.strip()[:80], screen if screen in memory.SCREENS else "", symbol[:40],
                         state if state in memory.STATES and mine else "", session if session in memory.SESSIONS else "",
                         _date(since), _date(until))
    found = memory.search(db, whose.id, want, private=mine, page=max(1, min(page, 50)), first=base["ctx"].rules.first)
    if mine:
        tasks.add_task(_catch_up(db, whose.id))
    days: list[tuple[Optional[date], list[memory.Item]]] = []
    for item in found.items:
        if not days or days[-1][0] != item.picture.day:
            days.append((item.picture.day, []))
        days[-1][1].append(item)
    asked = {k: v for k, v in dict(player=player, q=want.q, screen=want.screen, symbol=want.symbol, state=want.state,
                                   session=want.session, since=since if want.since else "", until=until if want.until else "").items() if v}
    return web.render(request, "pictures.html", {
        "shell": base, "whose": whose, "mine": mine, "want": want, "found": found, "days": days,
        "more": f"/pictures?{urlencode(asked | {'page': page + 1})}" if found.more else "",
        "since": since if want.since else "", "until": until if want.until else "",
        "players": [p for p in base["ctx"].players], "sessions": memory.SESSIONS,
        "note": "It is gone for good." if note == "deleted" else "", "title": "Pictures",
    })


_catching: set[int] = set()


def _catch_up(db: Session, player_id: int):
    make = sessionmaker(db.get_bind(), expire_on_commit=False)

    def work() -> None:
        if player_id in _catching:
            return
        _catching.add(player_id)
        try:
            with make() as own:
                try:
                    storage: Optional[Storage] = services_storage()
                except Exception:
                    storage = None
                memory.catch_up(own, storage, player_id)
        except Exception:
            memory.log.exception("looking through the older pictures of player %s", player_id)
        finally:
            _catching.discard(player_id)

    return work


def services_storage() -> Storage:
    return web.get_storage()


class Hashes(BaseModel):
    hashes: list[str]
    player: int = 0


@router.post("/pictures/known")
def known(request: Request, asked: Hashes, db: Session = Depends(get_db)):
    """Which of these files (SHA-256) the player sent before. The browser asks before it uploads."""
    viewer = web.viewer_of(request)
    player_id = asked.player or viewer.id
    web.require_owner(request, player_id)
    hashes = [h.lower() for h in asked.hashes[:40] if len(h) == 64]
    pictures = memory.find(db, player_id, hashes)
    found, first = memory.items(db, list(pictures.values())), control.rules(db).first
    return JSONResponse({"known": {
        i.picture.sha256: {"id": i.picture.id, "state": i.state, "words": memory.said_about(i, first)} for i in found
    }})


@router.get("/pictures/{picture_id:int}")
def detail(request: Request, picture_id: int, note: str = "", db: Session = Depends(get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    item = picture_for(request, db, picture_id)
    picture = item.picture
    frames = list(db.scalars(select(StoredPicture).where(StoredPicture.parent_id == picture.id).order_by(StoredPicture.frame_index)))
    mine = _owner(request, picture.player_id)
    return web.render(request, "picture.html", {
        "shell": base, "item": item, "picture": picture, "owner": db.get(Player, picture.player_id), "mine": mine,
        "may_change": mine and not web.viewer_of(request).view_only, "frames": frames,
        "orders": [t for t in memory.orders_on(db, picture) if t.week_id in {w.id for w in base["ctx"].weeks}], "events": EVENTS, "zone": services.app_tz(),
        "note_saved": note == "1", "title": item.title,
    })


def _file(data: bytes, mime: str) -> Response:
    return Response(data, media_type=mime, headers=KEEP)


@router.get("/pictures/{picture_id:int}/file")
def whole_file(request: Request, picture_id: int, db: Session = Depends(get_db), storage: Storage = Depends(web.storage_dependency)):
    picture = picture_for(request, db, picture_id).picture
    try:
        data = storage.get(picture.stored_path)
    except StorageError as exc:
        raise HTTPException(404, "The picture's file is no longer in storage.") from exc
    return _file(data, services.MIME_BY_EXT.get(Path(picture.stored_path).suffix, "application/octet-stream"))


@router.get("/pictures/{picture_id:int}/small")
def small_file(request: Request, picture_id: int, db: Session = Depends(get_db), storage: Storage = Depends(web.storage_dependency)):
    picture = picture_for(request, db, picture_id).picture
    if picture.kind == "video" and picture.frame_index < 0:  # a recording is shown by its first frame
        frame = db.scalar(select(StoredPicture).where(StoredPicture.parent_id == picture.id).order_by(StoredPicture.frame_index).limit(1))
        if frame is None:
            raise HTTPException(404, "This recording has no still to show.")
        picture = frame
    try:
        return _file(*memory.thumbnail(db, storage, picture))
    except (StorageError, OSError) as exc:
        raise HTTPException(404, "The picture's file is no longer in storage.") from exc


@router.post("/pictures/{picture_id:int}/note")
def write_note(request: Request, picture_id: int, note: str = Form(""), db: Session = Depends(get_db)):
    picture = picture_for(request, db, picture_id, change=True).picture
    picture.note = note.strip()[: memory.MAX_NOTE]
    memory.describe(picture)
    db.commit()
    return RedirectResponse(f"/pictures/{picture.id}?note=1", status_code=303)


@router.post("/pictures/{picture_id:int}/delete")
def delete_picture(request: Request, picture_id: int, sure: str = Form(""), db: Session = Depends(get_db),
                   storage: Storage = Depends(web.storage_dependency)):
    item = picture_for(request, db, picture_id, change=True)
    if item.state != "aside" or item.picture.parent_id:
        raise HTTPException(409, "This picture belongs to a day, so it stays. Only pictures that were set aside can be deleted.")
    if not sure:
        return RedirectResponse(f"/pictures/{picture_id}", status_code=303)
    memory.delete_for_good(db, storage, item.picture)
    return RedirectResponse("/pictures?note=deleted", status_code=303)


@router.get("/pictures/{picture_id:int}/note")
@router.get("/pictures/{picture_id:int}/delete")
def picture_actions_get(picture_id: int):
    return RedirectResponse(f"/pictures/{picture_id}", status_code=303)


# ---------------------------------------------------------------------------
# One saved order
# ---------------------------------------------------------------------------

def _week_open(db: Session, player: Player, week: Week) -> bool:
    ctx = services.load_context(db)
    return ctx is not None and any(w.id == week.id for w in services.submittable_weeks(ctx, player))


def _order(db: Session, order_id: int) -> tuple[Trade, Player, Week]:
    trade = db.get(Trade, order_id)
    if trade is None:
        raise HTTPException(404, "That order does not exist. It may have been removed; its week's change log says so.")
    return trade, db.get(Player, trade.player_id), _shown_week(db, trade.week_id)


def _shown_week(db: Session, week_id: int) -> Week:
    week = db.get(Week, week_id)
    web.must_show(db, week)
    return week


def _may_correct(request: Request, db: Session, player: Player, week: Week) -> bool:
    """The admin corrects any week (each change is on the week's log); a player their own open
    weeks, unless the admin keeps corrections to themself."""
    viewer = web.viewer_of(request)
    if viewer is None or not viewer.may_act_for(player.id):
        return False
    if viewer.is_admin:
        return True
    ctx = services.load_context(db)
    return (ctx is not None and ctx.rules.app["corrections"] == "open" and not ctx.rules.upload_stop(player.id)
            and _week_open(db, player, week))


def _changer(request: Request, db: Session, player: Player, week: Week) -> Player:
    viewer = _writes(request, player.id)
    if not _may_correct(request, db, player, week):
        raise HTTPException(409, "Only the admin can correct orders right now." if _week_open(db, player, week)
                            else "That week is closed, so its orders stay as they are.")
    return db.get(Player, viewer.id)


def order_page(request: Request, db: Session, player: Player, week: Week, trade: Optional[Trade], *, values=None, errors=None,
               note: str = "", day: Optional[date] = None, status_code: int = 200):
    base = web.shell(db)
    may = _owner(request, player.id) and not web.viewer_of(request).view_only
    log = changes.of_trade(db, trade.id) if trade is not None else []
    names = {p.id: p.name for p in db.scalars(select(Player))}
    return web.render(request, "order.html", {
        "shell": base, "trade": trade, "player": player, "week": week, "day": day,
        "number": base["ctx"].number(week), "open": _may_correct(request, db, player, week) if may else _week_open(db, player, week), "may": may,
        "values": values if values is not None else edits.shown(trade, day), "errors": errors or {},
        "labels": edits.LABELS, "main": edits.MAIN, "rest": edits.MORE, "numeric": services.extraction.NUMERIC_FIELDS,
        "pictures": memory.pictures_of(db, trade) if trade is not None else [],
        "session": memory.session_of(trade.closing_time, memory.zone_of(player)) if trade is not None else "",
        "log": log, "kinds": changes.KINDS, "differences": changes.differences, "names": names, "zone": services.app_tz(),
        "note": note, "title": "Add an order" if trade is None else f"{present.word(trade.side)} {trade.symbol}",
    }, status_code=status_code)


ORDER_NOTES = {"saved": "Saved. The week was checked again with it.", "same": "Nothing was different, so nothing changed.",
               "added": "Added. The week was checked again with it.", "undone": "Undone. The order is as it was before."}


@router.get("/orders/{order_id:int}")
def order_get(request: Request, order_id: int, note: str = "", db: Session = Depends(get_db)):
    trade, player, week = _order(db, order_id)
    return order_page(request, db, player, week, trade, note=ORDER_NOTES.get(note, ""))


async def _posted(request: Request) -> dict[str, str]:
    return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}


@router.post("/orders/{order_id:int}")
def order_change(request: Request, order_id: int, tasks: BackgroundTasks, form: dict = Depends(_posted), db: Session = Depends(get_db)):
    trade, player, week = _order(db, order_id)
    by = _changer(request, db, player, week)
    try:
        line = edits.change(db, trade, form, by)
    except edits.EditError as exc:
        db.rollback()
        return order_page(request, db, player, week, trade, values=form, errors=exc.errors, status_code=400)
    if line is not None:
        tasks.add_task(challenge_pages.study_work(db, player.id))
    return RedirectResponse(f"/orders/{order_id}?note={'saved' if line else 'same'}", status_code=303)


@router.post("/orders/{order_id:int}/remove")
def order_remove(request: Request, order_id: int, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    trade, player, week = _order(db, order_id)
    by = _changer(request, db, player, week)
    line = edits.remove(db, trade, by)
    tasks.add_task(challenge_pages.study_work(db, player.id))
    return RedirectResponse(f"/changes?player={player.id}&week={week.week_start}&removed={line.id}", status_code=303)


@router.get("/orders/{order_id:int}/remove")
def order_remove_get(order_id: int):
    return RedirectResponse(f"/orders/{order_id}", status_code=303)


def _new_target(request: Request, db: Session, player: str, day: str) -> tuple[Player, Week, date, Player]:
    person, week, trading_day = web._day_target(request, db, player, day)
    return person, week, trading_day, _changer(request, db, person, week)


@router.get("/orders/new")
def order_new(request: Request, player: str = "", day: str = "", db: Session = Depends(get_db)):
    person, week, trading_day, _ = _new_target(request, db, player or str(web.viewer_of(request).id), day)
    return order_page(request, db, person, week, None, day=trading_day)


@router.post("/orders/new")
def order_add(request: Request, tasks: BackgroundTasks, form: dict = Depends(_posted), db: Session = Depends(get_db)):
    person, week, trading_day, by = _new_target(request, db, form.get("player", ""), form.get("day", ""))
    try:
        trade = edits.add(db, person, week, form, by)
    except edits.EditError as exc:
        db.rollback()
        return order_page(request, db, person, week, None, values=form, errors=exc.errors, day=trading_day, status_code=400)
    tasks.add_task(challenge_pages.study_work(db, person.id))
    return RedirectResponse(f"/orders/{trade.id}?note=added", status_code=303)


CHANGE_NOTES = {"undone": "Undone. The order is as it was before.", "gone": "The added order is taken out again."}


@router.get("/changes")
def change_log(request: Request, player: str = "", week: str = "", removed: int = 0, note: str = "", db: Session = Depends(get_db)):
    return changes_page(request, db, player, week, removed, CHANGE_NOTES.get(note, ""))


def changes_page(request: Request, db: Session, player: str, week: str, removed: int = 0, note: str = "", status_code: int = 200):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    person = db.get(Player, int(player)) if player.isdigit() else db.get(Player, web.viewer_of(request).id)
    shown = web.find_week(base, week) if week else base["ctx"].current
    if person is None or shown is None:
        raise HTTPException(404, "There is no change log for that.")
    return web.render(request, "changes.html", {
        "shell": base, "player": person, "week": shown, "number": base["ctx"].number(shown),
        "log": changes.of_week(db, person.id, shown.id), "kinds": changes.KINDS, "differences": changes.differences,
        "labels": edits.LABELS, "names": {p.id: p.name for p in db.scalars(select(Player))}, "zone": services.app_tz(),
        "removed": removed, "may": _may_correct(request, db, person, shown),
        "note": note, "title": "Changes",
    }, status_code=status_code)


@router.post("/changes/{change_id:int}/undo")
def change_undo(request: Request, change_id: int, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    line = db.get(TradeChange, change_id)
    if line is None:
        raise HTTPException(404, "That change does not exist.")
    player, week = db.get(Player, line.player_id), _shown_week(db, line.week_id)
    by = _changer(request, db, player, week)
    here = f"/changes?player={player.id}&week={week.week_start}"
    try:
        edits.undo(db, line, by)
    except edits.EditError as exc:
        db.rollback()
        return changes_page(request, db, str(player.id), f"{week.week_start}", note=str(exc), status_code=409)
    tasks.add_task(challenge_pages.study_work(db, player.id))
    return RedirectResponse(f"{here}&note={'gone' if line.kind == 'added' else 'undone'}", status_code=303)


@router.get("/changes/{change_id:int}/undo")
def change_undo_get(change_id: int):
    return RedirectResponse("/changes", status_code=303)


@router.post("/days/correct")
def day_correct(request: Request, tasks: BackgroundTasks, record: int = Form(0), equity: str = Form(""), notes: str = Form(""),
                db: Session = Depends(get_db)):
    """The equity and the note saved with a day."""
    line = db.get(DayRecord, record)
    if line is None:
        raise HTTPException(404, "That day has no record to correct.")
    player, week = db.get(Player, line.player_id), _shown_week(db, line.week_id)
    by = _changer(request, db, player, week)
    here = f"/days?week={week.week_start}&player={player.id}"
    try:
        if equity.strip():
            edits.set_equity(db, player, week, line, equity, by)
    except edits.EditError as exc:
        db.rollback()
        code = next((code for code, words in edits.EQUITY_PROBLEMS.items() if words == str(exc)), "number")
        return RedirectResponse(f"{here}&problem={code}#d-{line.day}", status_code=303)
    line.note = notes.strip()[:500]
    db.commit()
    tasks.add_task(challenge_pages.study_work(db, player.id))
    return RedirectResponse(f"{here}&corrected={line.day}#d-{line.day}", status_code=303)


@router.post("/submit/{submission_id:int}/day")
def upload_to_day(request: Request, submission_id: int, day: str = Form(""), db: Session = Depends(get_db)):
    """The orders are from another day than the one the upload was sent for: move it there."""
    submission = web.load_submission(db, submission_id)
    _writes(request, submission.player_id)
    web.may_send(request, services.load_context(db), submission.player_id)
    chosen = web.picked_day(day)
    if chosen is not None:
        services.move_upload(db, submission, chosen)
    return RedirectResponse(f"/submit/{submission_id}/confirm", status_code=303)
