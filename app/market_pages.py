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

from . import activity, auth, markets, options, push, services, voting
from . import main as web
from .models import Player, Trade
from .voting import VoteError

router = APIRouter()
ASKED_ON = ("/", "/submit", "/challenges", "/breakdown", "/history", "/days")  # where the vote opens over the page


def ask_vote(request: Request, shell: Optional[dict], me) -> Optional[voting.Vote]:
    """The vote to open over this page: one the reader still owes, unless the admin wants it quiet."""
    vote = (shell or {}).get("vote")
    if vote is None or me is None or not vote.owes(me.id) or request.url.path not in ASKED_ON:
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
    if start.weekday() or not base["ctx"].first <= start <= base["ctx"].current.week_start + timedelta(days=7):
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


@router.post("/market/idea")
def market_idea(request: Request, name: str = Form(""), db: Session = Depends(web.get_db)):
    """A player asks for a market that is not on the list. Only the admin puts it there."""
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    player = signed_in(request, db)
    if player.view_only:
        raise HTTPException(403, "You are view only.")
    try:
        name = voting.suggest(db, base["data"].book, player, name[:80])
    except VoteError as exc:
        return went_wrong(request, exc)
    activity.record("market-idea", request, player=player.id, name=player.name, market=name)
    return RedirectResponse("/market#ideas", status_code=303)


@router.get("/market/vote")
@router.get("/market/idea")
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
def admin_market(request: Request, idea: str = "", db: Session = Depends(web.get_db)):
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
        "days": voting.DAYS, "asks": voting.ASKS, "ties": voting.TIES, "senders": voting.SENDERS, "placed": placed,
        "vote": base["vote"], "vote_days": vote_days(base["vote"]) if base["vote"] is not None else None,
        "max_least": voting.MAX_LEAST, "max_note": voting.MAX_NOTE, "names": {p.id: p.name for p in ctx.players},
        "known": {m.name.casefold() for m in book.catalogue.values()}, "idea": idea[:24],
        "record": options.history(db, "market", 60),
    })


def _done(request: Request, message: str, anchor: str = "", to: str = "/admin/market") -> RedirectResponse:
    return web.admin_note(request, to=f"{to}{anchor}", done=message)


def _failed(request: Request, exc: Exception, anchor: str = "", to: str = "/admin/market") -> RedirectResponse:
    return web.admin_note(request, to=f"{to}{anchor}", error=str(exc))


def vote_days(vote: voting.Vote) -> dict:
    """What the two date boxes of a vote that is not out yet start with and allow."""
    opens = max(vote.opens, services.now().astimezone(services.app_tz()) + timedelta(hours=1)).replace(second=0, microsecond=0)
    return {"opens": opens, "today": services.today(), "last": vote.week_end}


def _from(came: str) -> str:
    """The page a form was on: the Admin page has the vote's buttons too."""
    return "/admin" if came == "admin" else "/admin/market"


def _when(day: str, at: str) -> datetime:
    try:
        return datetime.combine(date.fromisoformat(day), voting.clock(at), tzinfo=services.app_tz())
    except ValueError as exc:
        raise VoteError("Pick a day and a time like 09:00.") from exc


def _told(count: int, people: int) -> str:
    if not people:
        return "Everyone has voted already."
    return f"The alert went to {count} device{'' if count == 1 else 's'}." if count else \
        "No device takes alerts yet, so they see it when they open the app."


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
            "ask": str(form.get("ask", "")), "tie": str(form.get("tie", "")), "by": str(form.get("by", "clock")),
            "secret": form.get("secret") == "1", "rest": form.get("rest") == "1", "least": int(str(form.get("least") or 0)),
            "note": str(form.get("note", "")),
        }, person, services.now(), services.app_tz())
    except VoteError as exc:
        return _failed(request, exc)
    except ValueError:
        return _failed(request, VoteError("Pick a day from the list, and a whole number of votes."))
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
    try:
        vote = week_vote(db, base, week)
        closes = _when(day, at)
        voting.reopen(db, base["data"].book, vote, closes, person, reason, services.now())
    except VoteError as exc:
        return _failed(request, exc)
    activity.record("admin-market-reopen", request, by=person.name, week=vote.number, closes=closes.isoformat())
    return _done(request, f"Voting for week {vote.number} is open until {closes:%A} {closes:%H:%M}.")


@router.post("/admin/market/send")
def admin_market_send(request: Request, week: str = Form(""), when: str = Form("now"), day: str = Form(""), at: str = Form(""),
                      end_day: str = Form(""), end_at: str = Form(""), alert: str = Form(""), came: str = Form("", alias="from"),
                      db: Session = Depends(web.get_db)):
    """Send the week's vote now, with an alert to everyone who votes, or set when it opens."""
    person, base = _admin(request, db)
    to, now = _from(came), services.now()
    try:
        vote = week_vote(db, base, week)
        opens = _when(day, at) if when == "later" else None
        closes = _when(end_day, end_at) if end_day else vote.closes
        voting.send(db, base["data"].book, vote, opens, closes, person, now)
    except VoteError as exc:
        return _failed(request, exc, to=to)
    activity.record("admin-market-send", request, by=person.name, week=vote.number, opens=opens.isoformat() if opens else "now")
    if opens is not None:
        return _done(request, f"The vote for week {vote.number} opens {opens:%A} {opens:%H:%M}. Everyone gets an alert then.", to=to)
    said = f"The vote for week {vote.number} is out, until {closes:%A} {closes:%H:%M}."
    vote = week_vote(db, base, week)
    if alert != "1":
        push.hush(db, base["ctx"], vote, now)
    else:
        said += " " + _told(push.ask_to_vote(db, base["ctx"], vote, now), len(vote.waiting))
    return _done(request, said, to=to)


@router.post("/admin/market/close")
def admin_market_close(request: Request, week: str = Form(""), came: str = Form("", alias="from"), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    to, ctx, book = _from(came), base["ctx"], base["data"].book
    try:
        vote = week_vote(db, base, week)
        voting.close(db, book, vote, person, services.now())
        voting.settle(db, ctx, book, services.now(), services.app_tz())
    except VoteError as exc:
        return _failed(request, exc, to=to)
    activity.record("admin-market-close", request, by=person.name, week=vote.number)
    row = book.weeks[vote.week_start]
    what = "It is a tie: pick the market below." if row.how == "tied" else \
        f"Week {vote.number} counts {book.get(row.market).name if row.market else 'every market'}."
    return _done(request, f"The vote is closed. {what}", to=to)


@router.post("/admin/market/remind")
def admin_market_remind(request: Request, week: str = Form(""), came: str = Form("", alias="from"), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    vote = week_vote(db, base, week)
    if vote.state != "open":
        return _failed(request, VoteError("There is no open vote to remind anyone of."), to=_from(came))
    count = push.ask_to_vote(db, base["ctx"], vote, services.now(), again=True)
    activity.record("admin-market-remind", request, by=person.name, week=vote.number, devices=count)
    return _done(request, _told(count, len(vote.waiting)), to=_from(came))


@router.post("/admin/market/enter")
def admin_market_enter(request: Request, week: str = Form(""), player: int = Form(0), market: str = Form(""), db: Session = Depends(web.get_db)):
    """Someone told the admin their vote: it is entered for them, and the record says so."""
    person, base = _admin(request, db)
    who = web.admin_player(db, base["ctx"], player)
    try:
        vote = week_vote(db, base, week)
        voting.enter(db, base["data"].book, vote, who, {"none": "", "back": None}.get(market, market), person, services.now())
    except VoteError as exc:
        return _failed(request, exc)
    activity.record("admin-market-enter", request, by=person.name, player=who.id, week=vote.number)
    return _done(request, f"{who.name}'s vote is {'taken back' if market == 'back' else 'in'}.")


@router.post("/admin/market/idea")
def admin_market_idea(request: Request, name: str = Form(""), do: str = Form(""), db: Session = Depends(web.get_db)):
    person, base = _admin(request, db)
    try:
        taken = voting.answer_idea(db, base["data"].book, name, do == "add", person)
    except VoteError as exc:
        return _failed(request, exc, "#ideas")
    if not taken:  # the app does not know which symbols it holds
        return RedirectResponse(f"/admin/market?idea={quote(name)}#own", status_code=303)
    activity.record("admin-market-idea", request, by=person.name, market=name[:24], added=do == "add")
    return _done(request, f"{name} is on the list." if do == "add" else "The suggestion is gone.", "#ideas")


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


for _path in ("options", "week", "reopen", "send", "close", "remind", "enter", "idea", "symbol", "own", "own/drop"):
    router.get(f"/admin/market/{_path}")(lambda: RedirectResponse("/admin/market", status_code=303))
