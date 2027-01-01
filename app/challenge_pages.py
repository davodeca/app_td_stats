"""The Challenge pages: what a player follows, every firm on file, comparing, and the profile.

The answers come from challenges.py (the player's saved trades) and rulebook.py (the firms'
published rules); nothing is worked out here. main.py includes this router at its end, so the
helpers below (render, shell, the sign-in guard) are the same ones every other page uses.
"""
from __future__ import annotations

import logging
import threading
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Optional
from urllib.parse import quote, urlencode
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from . import advice, challenges, control, finder, present, quality, rulebook, services
from . import main as web
from .challenge import ONE, STATES
from .challenges import ChallengeError
from .config import get_settings
from .models import Challenge, Player, utcnow
from .storage import Storage, StorageError

log = logging.getLogger("tradebattle.challenges")
router = APIRouter()
MOST_COMPARED = 4
MOST_SHOWN = 60  # plans on the "What suits you" page

web.templates.env.globals.update(
    usd=rulebook.usd, dec=Decimal, iso=date.fromisoformat, words=lambda proof: challenges.PROOF.get(proof, ""),
    challenge_states=STATES, proof_mark=challenges.proof_mark,
)


# ---------------------------------------------------------------------------
# Shared by the pages
# ---------------------------------------------------------------------------

_studying: set[int] = set()
_lock = threading.Lock()


def study_work(db: Session, player_id: int):
    """The job that compares a player's trades with every plan. It takes a while on a small server,
    so it runs after the page is sent, with a session of its own on the same database."""
    make = sessionmaker(db.get_bind(), expire_on_commit=False)

    def work() -> None:
        with _lock:
            if player_id in _studying:
                return
            _studying.add(player_id)
        try:
            with make() as own:
                player = own.get(Player, player_id)
                if player is not None:
                    rec = challenges.records(own, player)
                    challenges.refresh(own, player, rec)
                    challenges.study(own, player, rec)
        except Exception:  # the pages show the figures without it; the next visit tries again
            log.exception("comparing player %s with the plans", player_id)
        finally:
            _studying.discard(player_id)

    return work


def study_later(tasks: BackgroundTasks, db: Session, player_id: int) -> None:
    tasks.add_task(study_work(db, player_id))


def me_of(request: Request, db: Session) -> Player:
    player = db.get(Player, web.viewer_of(request).id)
    if player is None:
        raise HTTPException(404, "That player does not exist.")
    return player


def playing(request: Request, db: Session) -> Player:
    """The signed-in player, where the page changes something of theirs."""
    if web.viewer_of(request).view_only:
        raise HTTPException(403, "You are watching this battle, so you cannot follow a challenge in it.")
    return me_of(request, db)


def of(request: Request, db: Session, challenge_id: int, change: bool = False) -> Challenge:
    """A challenge: everyone in the battle may look at it, only its player may change it."""
    row = db.get(Challenge, challenge_id)
    if row is None:
        raise HTTPException(404, "That challenge does not exist.")
    if challenges.over_before(row, control.rules(db).first):
        raise HTTPException(404, web.PUT_AWAY)
    if change:
        web.require_owner(request, row.player_id)
        if web.viewer_of(request).view_only:
            raise HTTPException(403, "You are watching this battle, so you cannot change a challenge in it.")
    return row


def to(row: Challenge, note: str = "", place: str = "") -> RedirectResponse:
    return RedirectResponse(f"/challenges/{row.id}{'?note=' + quote(note) if note else ''}{place}", status_code=303)


NOTES = {
    "started": "Followed from now on. Every trade you save counts by itself.",
    "stopped": "Stopped. It stays in your list, and your trades are untouched.",
    "answered": "Your answers are kept. They count as your word, not as measured.",
    "profile": "It is on your profile now.",
    "off": "Taken off your profile. The record stays here.",
    "proof": "The picture is saved. Another player can check it now.",
    "checked": "Checked. The profile shows it as a real result.",
    "zone": "Saved. Days and news times follow that clock now.",
    "hidden": "Put away. The notice comes back when your trades meet another one.",
}


def problem(request: Request, db: Session, text: str, back: tuple[str, str]) -> HTMLResponse:
    return web.render(request, "challenge_problem.html", {
        "shell": web.shell(db), "title": "Not started", "text": text, "back": back,
    }, status_code=400)


def pop_ups(db: Session, player: Player) -> dict:
    """What to say once, on whichever page is opened next: a finished challenge, else one the trades meet."""
    row = db.scalar(select(Challenge).where(
        Challenge.player_id == player.id, Challenge.status.in_(challenges.FINISHED), Challenge.seen_at.is_(None),
    ).order_by(Challenge.finished_on.desc(), Challenge.id.desc()))
    if row is not None and not challenges.over_before(row, control.rules(db).first):
        rec = challenges.records(db, player)
        return {"done": challenges.evaluate(rec, row)}
    offers = challenges.found(db, player)
    return {"offer": offers[0], "offers": len(offers)} if offers else {}


def summary(db: Session, viewer, tasks: BackgroundTasks) -> dict:
    """For the week page: the running challenge nearest its target, and anything to say once."""
    if viewer is None or viewer.view_only or not (viewer.is_admin or control.rules(db).has("challenge", viewer.id)):
        return {}
    player = db.get(Player, viewer.id)
    if player is None:
        return {}
    running = list(db.scalars(select(Challenge).where(
        Challenge.player_id == player.id, Challenge.status.in_(("running", "met"))).order_by(Challenge.id.desc())))
    best = max(running, key=lambda r: (r.result or {}).get("progress", 0), default=None)
    out = {"row": best, "more": len(running) - 1, **pop_ups(db, player)}
    rec = challenges.records(db, player)
    if best is not None:
        out["view"] = challenges.evaluate(rec, best)
    if not challenges.studied(rec):
        study_later(tasks, db, player.id)
    return out


# ---------------------------------------------------------------------------
# What the player follows
# ---------------------------------------------------------------------------

@router.get("/challenges", response_class=HTMLResponse)
def mine(request: Request, tasks: BackgroundTasks, note: str = "", db: Session = Depends(web.get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    player = me_of(request, db)
    rec = challenges.records(db, player, base["ctx"])
    ready = challenges.studied(rec)
    if not ready:
        study_later(tasks, db, player.id)
    shown = challenges.views(db, rec)
    offers = challenges.found(db, player)
    others = list({o.firm.id: o for o in reversed(offers[1:]) if o.firm.id != offers[0].firm.id}.values())[::-1] if offers else []
    return web.render(request, "challenges.html", {
        "shell": base, "title": "Challenge", "player": player, "note": NOTES.get(note, ""), "ready": ready,
        "running": [v for v in shown if v.status in ("running", "met")],
        "over": [v for v in shown if v.status not in ("running", "met")],
        "offers": offers, "others": others, "fits": challenges.fits(player)[:3],
        "counts": {"firms": len(rulebook.firms()), "plans": sum(len(f.programs) for f in rulebook.firms().values())},
        "closed": rec.book.closed_count, "enough": advice.MIN_ADVICE, "pop": pop_ups(db, player),
    })


@router.post("/challenges/start")
def start(request: Request, firm: str = Form(""), program: str = Form(""), size: str = Form(""), when: str = Form("week"),
          day: str = Form(""), scaled: str = Form(""), db: Session = Depends(web.get_db)):
    player = playing(request, db)
    owner = rulebook.firm(firm)
    plan = owner.program(program) if owner else None
    try:
        chosen = plan.size_of(size) if plan else None
    except InvalidOperation:
        chosen = None
    if chosen is None:
        raise HTTPException(404, "That plan is not on file.")
    rec = challenges.records(db, player)
    scale = advice.right_scale(chosen.size, rec.equity) if scaled else ONE
    try:
        row = challenges.start(db, player, owner, plan, chosen, challenges.start_day(rec, when, day), None, scale)
    except ChallengeError as exc:
        return problem(request, db, str(exc), (f"/challenges/firms/{owner.id}?plan={plan.id}&size={chosen.size:f}", owner.name))
    challenges.refresh(db, player, rec)
    return to(row, "started")


@router.get("/challenges/casual", response_class=HTMLResponse)
def casual(request: Request, db: Session = Depends(web.get_db)):
    player = me_of(request, db)
    return web.render(request, "challenge_casual.html", {
        "shell": web.shell(db), "title": "Casual challenge", "presets": rulebook.CASUAL, "player": player, "values": {}, "error": "",
        "today": challenges.records(db, player).today,
    })


@router.post("/challenges/casual")
async def casual_start(request: Request, db: Session = Depends(web.get_db)):
    form = {key: value for key, value in (await request.form()).items() if isinstance(value, str)}
    player = playing(request, db)
    rec = challenges.records(db, player)
    try:
        row = challenges.start_casual(db, player, form, challenges.start_day(rec, form.get("when", "week"), form.get("day", "")))
    except ChallengeError as exc:
        return web.render(request, "challenge_casual.html", {
            "shell": web.shell(db), "title": "Casual challenge", "presets": rulebook.CASUAL, "player": player,
            "values": form, "error": str(exc), "today": rec.today,
        }, status_code=400)
    challenges.refresh(db, player, rec)
    return to(row, "started")


@router.post("/challenges/found")
def found(request: Request, tasks: BackgroundTasks, key: str = Form(""), do: str = Form("follow"), db: Session = Depends(web.get_db)):
    """The notice about a challenge the trades already meet: keep a record of it, or put it away."""
    player = playing(request, db)
    if do == "hide":
        challenges.put_away(db, player)
        return RedirectResponse("/challenges?note=hidden", status_code=303)
    try:
        row = challenges.take_found(db, player, key)
        challenges.refresh(db, player)
        if do == "profile" and row.status == "passed":
            challenges.put_on_profile(db, row)
            return to(row, "profile")
    except ChallengeError as exc:
        return problem(request, db, str(exc), ("/challenges", "Challenge"))
    return to(row, "" if row.status in challenges.FINISHED else "started")


@router.post("/challenges/zone")
def zone(request: Request, zone: str = Form(""), db: Session = Depends(web.get_db)):
    try:
        challenges.set_zone(db, playing(request, db), zone)
    except ChallengeError as exc:
        return problem(request, db, str(exc), ("/challenges", "Challenge"))
    return RedirectResponse("/challenges?note=zone", status_code=303)


# ---------------------------------------------------------------------------
# One challenge
# ---------------------------------------------------------------------------

@router.get("/challenges/{challenge_id:int}", response_class=HTMLResponse)
def one(request: Request, challenge_id: int, note: str = "", db: Session = Depends(web.get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    row = of(request, db, challenge_id)
    viewer = web.viewer_of(request)
    player = db.get(Player, row.player_id)
    mine_too = viewer.may_act_for(player.id) and not viewer.view_only
    rec = challenges.records(db, player, base["ctx"])
    view = challenges.evaluate(rec, row, with_odds=True)
    if view.report is not None and row.status != "stopped":
        challenges.refresh(db, player, rec)
    if viewer.id == player.id and row.status in challenges.FINISHED and row.seen_at is None:
        row.seen_at = utcnow()
        db.commit()
    legs = {leg.number: leg for leg in rec.whole.legs}
    following = db.scalar(select(Challenge).where(Challenge.previous_id == row.id, Challenge.status != "stopped"))
    return web.render(request, "challenge.html", {
        "shell": base, "title": view.title, "view": view, "row": row, "r": view.report, "player": player, "mine": mine_too,
        "legs": legs, "note": NOTES.get(note, ""), "proof_words": challenges.PROOF[view.proof], "following": following,
        "before": db.get(Challenge, row.previous_id) if row.previous_id else None,
        "checker": db.get(Player, row.proof_by) if row.proof_by else None, "can_check": viewer.id != player.id and not viewer.view_only,
        "curve": curve_of(view), "enough": (advice.MIN_TRADES, advice.MIN_DAYS), "clock": rulebook.clock_text(row.rules["clock"])
        if row.mode == "pro" else "", "zone": dict(challenges.zone_choices(player)).get(rec.book.zone, rec.book.zone),
        "zones": challenges.zone_choices(player) if mine_too and viewer.id == player.id else [],
        "closed": rec.book.closed_count,
    })


def curve_of(view: challenges.View) -> Optional[dict]:
    report = view.report
    if report is None or len(report.days) < 2:
        return None
    return present.challenge_curve([(d.balance, d.floor) for d in report.days], report.needed or report.target)


@router.post("/challenges/{challenge_id:int}/answer")
async def answer(request: Request, challenge_id: int, db: Session = Depends(web.get_db)):
    form = await request.form()
    row = of(request, db, challenge_id, change=True)
    answers = {key[4:]: value == "yes" for key, value in form.items() if key.startswith("say-") and value in ("yes", "no")}
    player = db.get(Player, row.player_id)
    try:
        challenges.answer(db, challenges.records(db, player), row, answers)
    except ChallengeError as exc:
        return problem(request, db, str(exc), (f"/challenges/{row.id}", "Back"))
    return to(row, "answered" if answers else "")


@router.post("/challenges/{challenge_id:int}/stop")
def stop(request: Request, challenge_id: int, db: Session = Depends(web.get_db)):
    row = of(request, db, challenge_id, change=True)
    challenges.stop(db, row)
    return RedirectResponse("/challenges?note=stopped", status_code=303)


@router.post("/challenges/{challenge_id:int}/seen")
def seen(request: Request, challenge_id: int, db: Session = Depends(web.get_db)):
    row = of(request, db, challenge_id, change=True)
    row.seen_at = row.seen_at or utcnow()
    db.commit()
    return to(row)


@router.post("/challenges/{challenge_id:int}/profile")
def on_profile(request: Request, challenge_id: int, on: str = Form("yes"), db: Session = Depends(web.get_db)):
    row = of(request, db, challenge_id, change=True)
    try:
        challenges.put_on_profile(db, row, on == "yes")
    except ChallengeError as exc:
        return problem(request, db, str(exc), (f"/challenges/{row.id}", "Back"))
    return to(row, "profile" if row.on_profile else "off")


@router.post("/challenges/{challenge_id:int}/next")
def begin_next(request: Request, challenge_id: int, db: Session = Depends(web.get_db)):
    row = of(request, db, challenge_id, change=True)
    player = db.get(Player, row.player_id)
    rec = challenges.records(db, player)
    try:
        after = challenges.begin_next(db, player, challenges.evaluate(rec, row))
    except ChallengeError as exc:
        return problem(request, db, str(exc), (f"/challenges/{row.id}", "Back"))
    challenges.refresh(db, player, rec)
    return to(after, "started")


@router.post("/challenges/{challenge_id:int}/proof")
def proof(request: Request, challenge_id: int, picture: UploadFile = File(...), db: Session = Depends(web.get_db),
          storage: Storage = Depends(web.storage_dependency)):
    """A picture of the firm's own result. Another player looks at it before the profile calls it real."""
    row = of(request, db, challenge_id, change=True)
    try:
        if row.mode != "pro" or row.status != "passed":
            raise ChallengeError("A picture of the real result goes with a passed firm challenge.")
        limit = get_settings().max_upload_mb
        data = picture.file.read(limit * 1024 * 1024 + 1)
        if len(data) > limit * 1024 * 1024:
            raise ChallengeError(f"The picture is larger than {limit} MB.")
        kept = quality.check_image(data, "The picture")
    except (ChallengeError, quality.QualityRejected) as exc:
        return problem(request, db, str(exc), (f"/challenges/{row.id}", "Back"))
    old = row.proof_path
    key = f"proof{row.player_id}/{uuid4().hex}{services.EXT_BY_MIME[kept.mime_type]}"
    storage.put(key, kept.data, kept.mime_type)
    row.proof_path, row.proof_at, row.proof_by, row.proof_checked_at = key, utcnow(), None, None
    db.commit()
    if old:
        try:
            storage.delete(old)
        except StorageError:
            log.warning("an old result picture could not be deleted")
    return to(row, "proof", "#real")


@router.post("/challenges/{challenge_id:int}/proof/check")
def proof_check(request: Request, challenge_id: int, looked: str = Form(""), db: Session = Depends(web.get_db)):
    row = of(request, db, challenge_id)
    try:
        challenges.check_proof(db, playing(request, db), row, looked)
    except ChallengeError as exc:
        return problem(request, db, str(exc), (f"/challenges/{row.id}", "Back"))
    return to(row, "checked", "#real")


@router.get("/challenges/{challenge_id:int}/proof")
def proof_file(request: Request, challenge_id: int, db: Session = Depends(web.get_db),
               storage: Storage = Depends(web.storage_dependency)):
    row = of(request, db, challenge_id)
    if not row.proof_path:
        return to(row)
    try:
        data = storage.get(row.proof_path)
    except StorageError as exc:
        raise HTTPException(404, "The picture is no longer in storage.") from exc
    kind = services.MIME_BY_EXT.get("." + row.proof_path.rsplit(".", 1)[-1], "application/octet-stream")
    return Response(data, media_type=kind, headers={"Cache-Control": "private, max-age=86400"})


@router.get("/challenges/start")
@router.get("/challenges/found")
@router.get("/challenges/zone")
def form_get():
    return RedirectResponse("/challenges", status_code=303)


@router.get("/challenges/{challenge_id:int}/{action}")
def form_get_one(challenge_id: int, action: str):
    """A form's address opened by hand (Back after an error): the challenge itself."""
    return RedirectResponse(f"/challenges/{challenge_id}", status_code=303)


# ---------------------------------------------------------------------------
# The firms
# ---------------------------------------------------------------------------

SHAPES = {"One step": "one", "Two steps": "two", "Three steps": "many", "Instant": "instant"}  # links from before the keywords
YOURS = {"best": "Best for you", "worst": "Worst for you"}
FIRST = 20  # firms on the page before "Show all"
SHOWN_KEYS = ("one", "two", "instant", "anytime", "nodays", "news", "weekend", "nobest", "fixed", "nodaily", "fee100", "keep90")


def fits_by_plan(player: Player) -> dict[tuple[str, str], challenges.Offer]:
    return {(o.firm.id, o.program.id): o for o in challenges.fits(player)}


def _boards(offers: list[challenges.Offer], here: str) -> list[dict]:
    """The ways to look at the firms: two from the player's own trades, the rest from the rules alone."""
    out = []
    if offers:
        firms = list({o.firm.id: o for o in reversed(offers)}.values())[::-1]  # each firm by its best plan
        poor = [o for o in reversed(firms) if o.data["level"] == "poor"]
        good = [o for o in firms if o.data["level"] != "poor"]
        out.append({"key": "best", "name": YOURS["best"], "own": True, "about": "Your trades against every rule",
                    "rows": [(o.firm.name, o.label, o.data["level"]) for o in good[:3]]})
        out.append({"key": "worst", "name": YOURS["worst"], "own": True, "about": "Rules your trades would break",
                    "rows": [(o.firm.name, present.plural(len(o.problems), "conflict"), "poor") for o in poor[:3]]})
    for r in finder.RANKINGS:
        out.append({"key": r.key, "name": r.name, "own": False, "about": r.about,
                    "rows": [(plan.firm.name, place.figure, "") for plan, place in finder.leaders(r.key)]})
    return [{**b, "here": b["key"] == here} for b in out]


def _line(facts: dict[str, str]) -> str:
    """'$3,000 to make, $2,000 to lose, 5 days': the three figures of a plan in one line."""
    parts = [f"{facts['target']} to make" if facts["target"].startswith("$") else "", f"{facts['max_loss']} to lose" if facts["max_loss"].startswith("$") else "",
             {"No minimum": "no minimum days", "1": "1 day", "1 winning": "1 winning day"}.get(facts["days"], f"{facts['days']} days")]
    text = ", ".join(p for p in parts if p)
    return text[:1].upper() + text[1:]


@router.get("/challenges/firms", response_class=HTMLResponse)
def firms(request: Request, tasks: BackgroundTasks, q: str = "", market: str = "", type: str = "", sort: str = "", by: str = "",
          size: str = "", budget: str = "", k: list[str] = Query(default=[]), all: str = "", db: Session = Depends(web.get_db)):
    player = me_of(request, db)
    rec = challenges.records(db, player)
    if not challenges.studied(rec):
        study_later(tasks, db, player.id)
    offers = challenges.fits(player)  # best first
    want = finder.wanted(q, market, size, budget, [*k, SHAPES.get(type, "")])
    by = {"fee": "cheap", "fit": "best"}.get(sort, sort) if not by else by
    usual = "best" if offers else "name"
    if by not in finder.RANKED and by not in (*YOURS, "name"):
        by = usual
    by_default = by == usual
    lacking = by in YOURS and not offers
    held = finder.matches(want)
    placed = {plan.key: (n, place) for n, (plan, place) in enumerate(finder.ranked(by, want.size))} if by in finder.RANKED else {}
    order = {f"{o.firm.id}/{o.program.id}": (n, o) for n, o in enumerate(offers)}
    groups: dict[str, list[finder.Plan]] = {}
    for plan in finder.plans():
        if plan.key in held:
            groups.setdefault(plan.firm.id, []).append(plan)
    rows = []
    for found in groups.values():
        place_of = placed if placed else order
        found.sort(key=lambda p: place_of.get(p.key, (9999,))[0])
        lead = found[0]
        fit = order.get(lead.key, (0, None))[1]
        if by == "worst" and (fit is None or fit.data["level"] != "poor"):
            continue  # one of its plans still suits
        place = placed.get(lead.key, (0, None))[1]
        about = place.size if place else fit.size if fit else None  # the account the figure on the row belongs to
        chosen = about or want.size_in(lead) or lead.program.size_near(rec.equity)
        facts = rulebook.facts(rulebook.rules_for(lead.firm, lead.program, lead.tests[0], chosen), chosen)
        rows.append({
            "firm": lead.firm, "plan": lead.program, "size": chosen, "fit": fit, "hits": held[lead.key], "line": _line(facts),
            "shown": [(name, facts[key][:1].upper() + facts[key][1:]) for key, name in COMPARED
                      if facts[key] and facts[key] not in ("Not stated", "Not given")],
            "payout": rulebook.payout_line(lead.firm, lead.program, chosen), "fee": facts["fee"] if chosen.fee is not None else "",
            "place": place, "at": place_of.get(lead.key, (9999,))[0], "more": found[1:],
        })
    name = lambda r: r["firm"].name.lower()
    rows.sort(key=(lambda r: (-r["at"], name(r))) if by == "worst" else name if by == "name" else (lambda r: (r["at"], name(r))))
    total = len(rows)
    shown = rows if all else rows[:FIRST]

    def link(**change) -> str:
        """This page with something else chosen."""
        now = {"q": want.q.strip(), "market": want.market, "size": f"{want.size:f}" if want.size else "",
               "budget": f"{want.budget:f}" if want.budget else "", "k": list(want.keys), "by": "" if by_default else by, **change}
        parts = [(key, v) for key, value in now.items() for v in (value if isinstance(value, list) else [value]) if v]
        return "/challenges/firms" + ("?" + urlencode(parts) if parts else "")

    counts = finder.counts(want)
    chips = [{"word": word, "on": word.key in want.all_keys, "typed": word.key in want.asked.keywords and word.key not in want.keys,
              "count": counts[word.key], "href": link(k=[x for x in want.keys if x != word.key] if word.key in want.keys else [*want.keys, word.key])}
             for word in finder.KEYWORDS]
    return web.render(request, "challenge_firms.html", {
        "shell": web.shell(db), "title": "Prop firms", "rows": shown, "total": total, "want": want, "by": by, "by_default": by_default, "link": link,
        "chips": chips, "first_chips": sorted((c for c in chips if c["on"] or c["word"].key in SHOWN_KEYS), key=lambda c: not c["on"]),
        "chip_groups": finder.GROUPS, "boards": _boards(offers, by), "ranking": finder.RANKED.get(by), "lacking": lacking,
        "left_out": finder.left_out(by) if by in finder.RANKED else 0, "sorts": {**YOURS, "name": "A to Z", **{r.key: r.name for r in finder.RANKINGS}},
        "markets": rulebook.MARKETS, "sizes": finder.sizes(), "budgets": finder.BUDGETS, "all": len(rulebook.firms()), "short": rulebook.short_usd,
        "listed": rulebook.listed(), "read": min(f.read for f in rulebook.firms().values()), "closed": rec.book.closed_count, "need": advice.MIN_ADVICE,
        "plans": len(finder.plans()),
    })


def picked(firm: rulebook.Firm, plan: str, size: str, equity: Decimal, best: Optional[challenges.Offer] = None):
    """The plan and size a link names, else the plan that suits best and the size nearest the account."""
    program = firm.program(plan) or (best.program if best else firm.programs[0])
    try:
        chosen = program.size_of(size) if size else None
    except InvalidOperation:
        chosen = None
    return program, chosen or program.size_near(equity)


@router.get("/challenges/firms/{firm_id}", response_class=HTMLResponse)
def firm_page(request: Request, firm_id: str, tasks: BackgroundTasks, plan: str = "", size: str = "", db: Session = Depends(web.get_db)):
    firm = rulebook.firm(firm_id)
    if firm is None:
        raise HTTPException(404, "That firm is not on file.")
    player = me_of(request, db)
    rec = challenges.records(db, player)
    if not challenges.studied(rec):
        study_later(tasks, db, player.id)
    fits = fits_by_plan(player)
    best = next((o for o in challenges.fits(player) if o.firm.id == firm.id), None)
    program, chosen = picked(firm, plan, size, rec.equity, best)
    fit = advice.fit(rec.book, firm, program, rec.equity, rec.today, chosen) if rec.book.closed_count else None
    stages = [(stage, rulebook.rules_for(firm, program, stage, chosen)) for stage in program.stages]
    scale = advice.right_scale(chosen.size, rec.equity)
    return web.render(request, "challenge_firm.html", {
        "shell": web.shell(db), "title": firm.name, "firm": firm, "program": program, "size": chosen, "fits": fits, "fit": fit,
        "facts": rulebook.facts(stages[0][1], chosen), "stages": stages, "payout": rulebook.payout_line(firm, program, chosen),
        "clock": rulebook.clock_text(program.clock), "clock_unclear": program.clock.get("unclear"), "scale": scale,
        "equity": rec.equity, "today": rec.today, "statuses": rulebook.STATUSES, "groups": GROUPS, "closed": rec.book.closed_count,
        "need": advice.MIN_ADVICE,
    })


GROUPS = (("goal", "To pass"), ("limit", "Limits"), ("conduct", "Not allowed"), ("info", "Good to know"))


@router.get("/challenges/compare", response_class=HTMLResponse)
def compare(request: Request, pick: list[str] = Query(default=[]), db: Session = Depends(web.get_db)):
    """Up to four plans side by side. A pick names a firm, or firm/plan/size."""
    player = me_of(request, db)
    rec = challenges.records(db, player)
    fits = challenges.fits(player)
    columns = []
    for item in pick[:MOST_COMPARED]:
        firm_id, _, rest = item.partition("/")
        plan, _, size = rest.partition("/")
        firm = rulebook.firm(firm_id)
        if firm is None:
            continue
        program, chosen = picked(firm, plan, size, rec.equity, next((o for o in fits if o.firm.id == firm.id), None))
        rules = rulebook.rules_for(firm, program, program.first, chosen)
        columns.append({
            "firm": firm, "program": program, "size": chosen, "facts": rulebook.facts(rules, chosen),
            "payout": rulebook.payout_line(firm, program, chosen), "value": f"{firm.id}/{program.id}/{chosen.size:f}",
            "fit": advice.fit(rec.book, firm, program, rec.equity, rec.today, chosen) if rec.book.closed_count else None,
        })
    return web.render(request, "challenge_compare.html", {
        "shell": web.shell(db), "title": "Compare", "columns": columns, "firms": list(rulebook.firms().values()),
        "most": MOST_COMPARED, "rows": COMPARED,
    })


COMPARED = (
    ("target", "Profit target"), ("max_loss", "Maximum loss"), ("max_mode", "How the floor moves"), ("daily_loss", "Daily loss"),
    ("daily_effect", "Reaching it"), ("days", "Trading days"), ("best_day", "Best day"), ("lots", "Position size"),
    ("overnight", "Overnight"), ("weekend", "Weekend"), ("news", "News"), ("time", "Time limit"), ("fee", "Fee"),
)


@router.get("/challenges/fit", response_class=HTMLResponse)
def suits(request: Request, tasks: BackgroundTasks, show: str = "best", db: Session = Depends(web.get_db)):
    """Every plan against the player's own trades, each with its reasons: the ones that suit, or the ones that do not."""
    player = me_of(request, db)
    rec = challenges.records(db, player)
    ready = challenges.studied(rec)
    if not ready:
        study_later(tasks, db, player.id)
    offers = challenges.fits(player)
    good = [o for o in offers if o.data["level"] != "poor"]
    poor = [o for o in reversed(offers) if o.data["level"] == "poor"]
    show = "worst" if show == "worst" else "best"
    listed = poor if show == "worst" else good
    return web.render(request, "challenge_fit.html", {
        "shell": web.shell(db), "title": "What suits you", "offers": listed[:MOST_SHOWN], "total": len(listed), "ready_any": bool(offers),
        "show": show, "views": (("best", YOURS["best"], len(good)), ("worst", YOURS["worst"], len(poor))),
        "habits": advice.habits(rec.book) if rec.book.legs else None, "closed": rec.book.closed_count, "need": advice.MIN_ADVICE,
    })


# ---------------------------------------------------------------------------
# The profile
# ---------------------------------------------------------------------------

@router.get("/profile")
def my_profile(request: Request):
    return RedirectResponse(f"/profile/{web.viewer_of(request).id}", status_code=303)


@router.get("/profile/{player_id}", response_class=HTMLResponse)
def profile(request: Request, player_id: int, db: Session = Depends(web.get_db)):
    base = web.shell(db)
    if base is None:
        return web.not_seeded(request)
    everyone = {p.id: p for p in base["ctx"].season_players()}
    player = everyone.get(player_id) or db.get(Player, player_id)
    if player is None:
        raise HTTPException(404, "That player does not exist.")
    page = challenges.profile(db, player, base["data"])
    season = base["data"].summary.players.get(player.id)
    start = page.rec.equity
    return web.render(request, "profile.html", {
        "shell": base, "title": player.name, "player": player, "p": page, "season": season, "start": start,
        "others": [p for p in everyone.values() if p.id != player.id],
        "own": web.viewer_of(request).id == player.id,
    })
