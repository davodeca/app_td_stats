"""The market pages: the weekly vote for everyone, and how it runs for the admin.

The rules are in voting.py and the sorting of symbols in markets.py; these routes only read the
form, check who is asking and send the browser on. main.py includes this router at its end, so
the page helpers and the sign-in guard are the ones every other page uses.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import activity, auth, markets, options, services, voting
from . import main as web
from .models import Player, Trade
from .voting import VoteError

router = APIRouter()
ASKED_ON = ("/", "/submit", "/challenges", "/breakdown", "/history", "/days")  # where the vote opens over the page


def ask_vote(request: Request, shell: Optional[dict], me) -> Optional[voting.Vote]:
    """The vote to open over this page: one the reader still owes, unless the admin wants it quiet."""
    vote = (shell or {}).get("vote")
    if vote is None or me is None or not vote.owes(me.id) or web.as_player(request) or request.url.path not in ASKED_ON:
        return None
    return vote if shell["data"].book.options["ask"] != "quiet" else None


web.templates.env.globals.update(ask_vote=ask_vote, vote_how=voting.HOW)


def signed_in(request: Request, db: Session) -> Player:
    return db.get(Player, web.viewer_of(request).id)


def week_vote(db: Session, base: dict, week: str) -> voting.Vote:
    try:
        start = date.fromisoformat(week)
    except ValueError as exc:
        raise HTTPException(404, "That week does not exist.") from exc
    first = services.monday_of(base["ctx"].season.started_on)
    if start.weekday() or not first <= start <= base["ctx"].current.week_start + timedelta(days=7):
        raise HTTPException(404, "That week is not part of this season.")
    return voting.vote_of(db, base["ctx"], base["data"].book, start, services.now(), services.app_tz())


def open_questions(db: Session, base: dict) -> list[dict]:
    """Symbols somebody traded in a week with an official market that nobody has placed yet."""
    out: dict[str, dict] = {}
    book, ctx = base["data"].book, base["ctx"]
    names = {p.id: p for p in ctx.players}
    for (player_id, week_id), aside in base["data"].aside.items():
        week = next(w for w in ctx.weeks if w.id == week_id)
        for symbol in aside.unsure:
            entry = out.setdefault(symbol, {"symbol": symbol, "week": week, "players": [], "guess": book.place(symbol, week.week_start).market})
            if names[player_id] not in entry["players"]:
                entry["players"].append(names[player_id])
            entry["week"] = max(entry["week"], week, key=lambda w: w.week_start)
    return list(out.values())


def past_weeks(db: Session, base: dict) -> list[voting.Vote]:
    """Every week that has been decided, newest first."""
    ctx, book = base["ctx"], base["data"].book
    now, zone = services.now(), services.app_tz()
    return [voting.vote_of(db, ctx, book, start, now, zone) for start in sorted(book.weeks, reverse=True) if book.weeks[start].how]


@router.get("/market", response_class=HTMLResponse)
def market_page(request: Request, problem: str = "", db: Session = Depends(web.get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    book = base["data"].book
    return web.render(request, "market.html", {
        "shell": base, "title": "Market", "book": book, "vote": base["vote"], "questions": open_questions(db, base),
        "past": past_weeks(db, base), "answers": sorted((r for rows in book.answers.values() for r in rows), key=lambda r: r.symbol),
        "record": options.history(db, "market", 40), "problem": problem[:200],
    })


def went_wrong(request: Request, exc: VoteError) -> RedirectResponse:
    return RedirectResponse(f"/market?problem={quote(str(exc))}", status_code=303)


@router.post("/market/vote")
def market_vote(request: Request, week: str = Form(""), market: str = Form(""), back: str = Form("/market"),
                db: Session = Depends(web.get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    player = signed_in(request, db)
    try:
        vote = week_vote(db, base, week)
        voting.cast(db, base["data"].book, vote, player, market, services.now())
    except VoteError as exc:
        return went_wrong(request, exc)
    activity.record("market-vote", request, player=player.id, name=player.name, week=vote.number, market=market or "no preference")
    return RedirectResponse(auth.safe_next(back), status_code=303)


@router.post("/market/symbol")
def market_symbol(request: Request, symbol: str = Form(""), market: str = Form(""), week: str = Form(""),
                  back: str = Form("/market"), db: Session = Depends(web.get_db)):
    """Which market is this? Anyone who plays may answer what is still open; only the admin corrects."""
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    player = signed_in(request, db)
    if player.view_only:
        raise HTTPException(403, "You are view only.")
    try:
        start = week_vote(db, base, week).week_start
        key = voting.say(db, base["data"].book, symbol[:80], market, player, start, services.now())
    except VoteError as exc:
        return went_wrong(request, exc)
    activity.record("market-symbol", request, player=player.id, name=player.name, symbol=key, market=market)
    return RedirectResponse(auth.safe_next(back), status_code=303)


@router.get("/market/vote")
@router.get("/market/symbol")
def market_get():
    return RedirectResponse("/market", status_code=303)


# ---------------------------------------------------------------------------
# Checking a day: what of it will not count, and what to ask
# ---------------------------------------------------------------------------

def rows_note(base: dict, week, symbols: list[str]) -> Optional[dict]:
    """For the check page: how many of these orders are outside the week's market, and which symbols to ask about."""
    book = base["data"].book
    official = book.official(week.week_start)
    if official is None:
        return None
    standing = [(s, book.standing(s, week.week_start)) for s in symbols if s]
    out = [s for s, state in standing if state == voting.OUT]
    asks = list(dict.fromkeys(markets.key(s) for s, state in standing if state == voting.UNSURE))
    if not out and not asks:
        return None
    return {"market": official, "out": len(out), "all": len(standing), "asks": asks, "choices": list(book.catalogue.values()),
            "guess": {key: book.place(key, week.week_start).market for key in asks}}


def save_answers(db: Session, base: dict, week, player: Player, form: dict) -> None:
    """The answers given on the check page ("market.ABCD" = "stocks"), once the day is saved."""
    for name, market in form.items():
        if name.startswith("market.") and market:
            try:
                voting.say(db, base["data"].book, name[7:87], market, player, week.week_start, services.now())
            except VoteError:
                continue  # answered by someone else meanwhile, or not on the list: the week page still asks


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------

@router.get("/admin/market", response_class=HTMLResponse)
def admin_market(request: Request, db: Session = Depends(web.get_db)):
    web.require_admin(request)
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    ctx, book = base["ctx"], base["data"].book
    now, zone = services.now(), services.app_tz()
    this, following = ctx.current.week_start, ctx.current.week_start + timedelta(days=7)
    traded = {key for (symbol,) in db.execute(select(Trade.symbol).distinct()) if (key := markets.key(symbol))}
    placed = [(key, book.place(key, this)) for key in sorted(traded | set(book.answers))]
    return web.render(request, "admin_market.html", {
        "shell": base, "title": "Market vote", "note": web.take_admin_note(request), "book": book, "options": book.options,
        "weeks": [voting.vote_of(db, ctx, book, start, now, zone) for start in (this, following)],
        "past": [v for w in reversed(ctx.weeks[:-1]) for v in [voting.vote_of(db, ctx, book, w.week_start, now, zone)]],
        "days": voting.DAYS, "asks": voting.ASKS, "ties": voting.TIES, "placed": placed,
        "record": options.history(db, "market", 60),
    })


def _done(request: Request, message: str, anchor: str = "") -> RedirectResponse:
    return web.admin_note(request, to=f"/admin/market{anchor}", done=message)


def _failed(request: Request, exc: Exception, anchor: str = "") -> RedirectResponse:
    return web.admin_note(request, to=f"/admin/market{anchor}", error=str(exc))


def _admin(request: Request, db: Session) -> tuple[Player, dict]:
    web.require_admin(request)
    base = web.shell(db)
    if base is None:
        raise HTTPException(404, "The battle is not set up yet.")
    return signed_in(request, db), base


@router.post("/admin/market/options")
async def admin_market_options(request: Request, db: Session = Depends(web.get_db)):
    form = await request.form()
    person, base = _admin(request, db)
    try:
        voting.set_options(db, base["data"].book, {
            "on": form.get("on") == "1", "ballot": [str(v) for v in form.getlist("ballot")],
            "opens": int(str(form.get("opens"))), "opens_at": str(form.get("opens_at", "")),
            "closes": int(str(form.get("closes"))), "closes_at": str(form.get("closes_at", "")),
            "ask": str(form.get("ask", "")), "tie": str(form.get("tie", "")),
        }, person, services.now(), services.app_tz())
    except VoteError as exc:
        return _failed(request, exc)
    except ValueError:
        return _failed(request, VoteError("Pick a day from the list."))
    activity.record("admin-market-options", request, by=person.name)
    return _done(request, "Saved. Weeks already decided keep their market.")


@router.post("/admin/market/week")
def admin_market_week(request: Request, week: str = Form(""), market: str = Form(""), reason: str = Form(""),
                      db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    try:
        vote = week_vote(db, base, week)
        voting.set_market(db, base["data"].book, vote, "" if market == "all" else market, person, reason, services.now())
    except VoteError as exc:
        return _failed(request, exc)
    activity.record("admin-market-week", request, by=person.name, week=vote.number, market=market)
    name = base["data"].book.get(market).name if market != "all" else "every market"
    return _done(request, f"Week {vote.number} counts {name}. The scores follow at once, and the change is on the record.")


@router.post("/admin/market/reopen")
def admin_market_reopen(request: Request, week: str = Form(""), day: str = Form(""), at: str = Form(""),
                        reason: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    zone = services.app_tz()
    try:
        vote = week_vote(db, base, week)
        try:
            closes = datetime.combine(date.fromisoformat(day), voting.clock(at), tzinfo=zone)
        except ValueError as exc:
            raise VoteError("Pick a day and a time like 09:00.") from exc
        voting.reopen(db, base["data"].book, vote, closes, person, reason, services.now())
    except VoteError as exc:
        return _failed(request, exc)
    activity.record("admin-market-reopen", request, by=person.name, week=vote.number, closes=closes.isoformat())
    return _done(request, f"Voting for week {vote.number} is open until {closes:%A} {closes:%H:%M}.")


@router.post("/admin/market/symbol")
def admin_market_symbol(request: Request, symbol: str = Form(""), market: str = Form(""), everywhere: str = Form(""),
                        db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    book = base["data"].book
    try:
        key = voting.say(db, book, symbol[:80], market, person, base["ctx"].current.week_start, services.now(), everywhere == "1")
    except VoteError as exc:
        return _failed(request, exc, "#symbols")
    activity.record("admin-market-symbol", request, by=person.name, symbol=key, market=market, everywhere=everywhere == "1")
    return _done(request, f"{key} counts as {book.get(market).name}"
                 + (", in past weeks too." if everywhere == "1" else " from this week on."), "#symbols")


@router.post("/admin/market/own")
def admin_market_own(request: Request, name: str = Form(""), symbols: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    try:
        voting.add_market(db, base["data"].book, name[:60], symbols[:2000], person, base["ctx"].current.week_start, services.now())
    except VoteError as exc:
        return _failed(request, exc, "#own")
    activity.record("admin-market-own", request, by=person.name, market=name[:60])
    return _done(request, "The market is on the list for the next vote.", "#own")


@router.post("/admin/market/own/drop")
def admin_market_drop(request: Request, market: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    try:
        voting.drop_market(db, base["data"].book, market, person)
    except VoteError as exc:
        return _failed(request, exc, "#own")
    activity.record("admin-market-drop", request, by=person.name, market=market)
    return _done(request, "The market is gone.", "#own")


for _path in ("options", "week", "reopen", "symbol", "own", "own/drop"):
    router.get(f"/admin/market/{_path}")(lambda: RedirectResponse("/admin/market", status_code=303))
