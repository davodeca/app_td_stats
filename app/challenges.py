"""Challenges in the database: starting one, following it, finding ones already met, the profile.

One source for everything: `trades`. Each answer here is worked out from the saved fills by
challenge.py and advice.py when it is shown. The table keeps what cannot be worked out again:
which challenge, from which day, the rules of that day, what the player answered, and the
picture of a real result.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Optional, Sequence
from zoneinfo import ZoneInfo, available_timezones

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import advice, analysis, challenge, present, rulebook, scoring, services
from .challenge import HUNDRED, ONE, ZERO, Check, Ledger, Report
from .config import get_settings
from .extraction import Unparseable, parse_typed_number
from .models import Challenge, Player, Submission, Trade, UnfilledOrder, Week, utcnow
from .rulebook import CASUAL, CASUAL_CLOCK, Firm, Program, Size, Stage, usd

log = logging.getLogger("tradebattle.challenges")

MOST_RUNNING = 6
ENGINE = "3"  # raise when the engine's answers change, so stored findings are worked out again
FINISHED = ("passed", "failed")

STATUS = {
    "running": "Running", "met": "Goals reached", "passed": "Passed", "failed": "Ended", "stopped": "Stopped",
}


class ChallengeError(ValueError):
    """Something the player can fix; the message says how."""


# ---------------------------------------------------------------------------
# A player's records
# ---------------------------------------------------------------------------

def zone_of(player: Player) -> str:
    """The zone of the times on their charts: what they chose, else the app's."""
    return player.chart_tz or get_settings().app_timezone


def set_zone(db: Session, player: Player, name: str) -> None:
    name = name.strip()
    if name and name not in available_timezones():
        raise ChallengeError("Pick a time zone from the list.")
    player.chart_tz = name or None
    player.prop_notes = _without_findings(player)
    db.commit()


ZONES = (
    "Europe/Sofia", "Europe/London", "Europe/Berlin", "Europe/Moscow", "Asia/Dubai", "Asia/Kolkata", "Asia/Singapore",
    "Asia/Tokyo", "Australia/Sydney", "Etc/UTC", "America/Sao_Paulo", "America/New_York", "America/Chicago",
    "America/Denver", "America/Los_Angeles",
)


def zone_choices(player: Player) -> list[tuple[str, str]]:
    """The common zones, with the one in use first."""
    names = list(dict.fromkeys([zone_of(player), get_settings().app_timezone, *ZONES]))
    now = utcnow()
    out = []
    for name in names:
        offset = now.astimezone(ZoneInfo(name)).utcoffset() or timedelta()
        hours = offset.total_seconds() / 3600
        sign = present.MINUS if hours < 0 else "+"
        place = "UTC" if name in ("Etc/UTC", "UTC") else name.split("/")[-1].replace("_", " ")
        out.append((name, place if place == "UTC" else f"{place} (UTC{sign}{abs(hours):g})"))
    return out


@dataclass
class Records:
    """Everything saved for one player, read once per request."""
    player: Player
    fills: list[Trade]
    orders: list[UnfilledOrder]
    book: Ledger
    equity: Decimal
    today: date  # on the player's clock
    weeks: dict[int, Week]
    subs: dict[int, Submission]
    playing: list[Week]  # the weeks they take part in
    whole: Ledger  # the book with the weeks the admin put away: a challenge counts from its own first day
    paired: list[Trade]  # every fill, those weeks too, so a position carried over keeps its entry
    since: Optional[date] = None  # the first day the app shows, when weeks are put away

    @property
    def key(self) -> str:
        """The fingerprint of all that findings depend on."""
        digest = hashlib.sha256(f"{ENGINE}|{rulebook.version()}|{self.book.zone}|{self.equity}".encode())
        for f in self.fills:
            digest.update(
                f"{f.id}|{f.symbol}|{f.side}|{f.qty}|{f.fill_price}|{f.commission}|{f.pnl}|{f.closing_time}|{f.stop_loss}|{f.flags};".encode())
        for week_id, sub in sorted(self.subs.items()):
            digest.update(f"{week_id}|{sub.reconciled}|{sub.pending};".encode())
        return digest.hexdigest()[:20]


def records(db: Session, player: Player, ctx: Optional[services.Context] = None) -> Records:
    """What the app shows of a player. Weeks the admin put away stay out of every list and figure; only a
    challenge that began in them still counts their trades."""
    fills = list(db.scalars(select(Trade).where(Trade.player_id == player.id).order_by(Trade.closing_time, Trade.id)))
    orders = list(db.scalars(
        select(UnfilledOrder).where(UnfilledOrder.player_id == player.id).order_by(UnfilledOrder.closing_time, UnfilledOrder.id)
    ))
    ctx = ctx or services.load_context(db)
    subs = {s.week_id: s for s in db.scalars(select(Submission).where(Submission.player_id == player.id))}
    weeks = {w.id: w for w in (ctx.weeks if ctx else [])}
    playing = [w for w in weeks.values() if ctx.plays(player.id, w)] if ctx else []
    zone = zone_of(player)
    whole = book = challenge.ledger(fills, orders, zone)
    shown, since = fills, None
    if ctx and ctx.earlier:
        since, shown = ctx.first, [f for f in fills if f.week_id in weeks]
        orders = [o for o in orders if o.week_id in weeks]
        subs = {week_id: sub for week_id, sub in subs.items() if week_id in weeks}
        book = challenge.Ledger([leg for leg in whole.legs if leg.closed is None or leg.closed.date() >= since], zone,
                                sum(1 for f in shown if scoring.marked(f, scoring.OPENED_EARLIER)))
    return Records(
        player, shown, orders, book, ctx.start_of(player) if ctx else Decimal(player.start_equity),
        utcnow().astimezone(ZoneInfo(zone)).date(), weeks, subs, sorted(playing, key=lambda w: w.week_start), whole, fills, since,
    )


def over_before(row: Challenge, since: Optional[date]) -> bool:
    """Whether a challenge was over before the first week the app shows. Its row stays as it was written down."""
    return since is not None and row.status not in ("running", "met") and (row.finished_on or row.started_on) < since


def gaps(rec: Records, started: date, until: Optional[date] = None) -> list[str]:
    """Weeks of the challenge whose records are not complete, in words."""
    out = []
    end = until or rec.today
    first = rec.playing[0].week_start if rec.playing else None
    for number, week in enumerate(rec.playing, 1):
        if week.week_end < started or week.week_start > end:
            continue
        number = (week.week_start - first).days // 7 + 1 if first else number
        name = f"Week of {present.day(week.week_start)}"
        sub = rec.subs.get(week.id)
        if sub is None or not sub.saved:
            if week.week_end < rec.today:
                out.append(f"{name} has no saved trades")
        elif sub.pending:
            out.append(f"{name} has an upload you have not saved")
        elif sub.finished and not sub.reconciled:
            out.append(f"{name} does not add up with the account")
    return out


# ---------------------------------------------------------------------------
# Starting one
# ---------------------------------------------------------------------------

def _snapshot(rules: list[dict], clock: dict, markets: Sequence[str], read: Optional[date], simple: bool) -> dict:
    return {"rules": rules, "clock": rulebook.clock_of(clock), "markets": list(markets),
            "read": read.isoformat() if read else None, "simple": simple}


def _room_for_one(db: Session, player: Player) -> None:
    running = db.scalars(select(Challenge.id).where(
        Challenge.player_id == player.id, Challenge.status.in_(("running", "met"))))
    if len(list(running)) >= MOST_RUNNING:
        raise ChallengeError(f"You follow {MOST_RUNNING} challenges already. Stop one first.")


def start(db: Session, player: Player, firm: Firm, program: Program, size: Size, started_on: date,
          stage: Optional[Stage] = None, scale: Decimal = ONE, origin: str = "chosen",
          previous: Optional[Challenge] = None) -> Challenge:
    """Follow a firm's challenge with its rules as they are on file today."""
    _room_for_one(db, player)
    stage = stage or program.first
    row = Challenge(
        player_id=player.id, mode="pro", origin=origin, firm_id=firm.id, program_id=program.id, stage_id=stage.id,
        firm_name=firm.name, program_name=program.name, stage_name=stage.name, size=size.size, scale=scale,
        started_on=started_on, previous_id=previous.id if previous else None, status="running",
        rules=_snapshot(rulebook.rules_for(firm, program, stage, size), program.clock, program.markets, firm.read, False),
    )
    db.add(row)
    db.commit()
    return row


def number_from(text: Any, name: str, low: Decimal, high: Decimal, needed: bool = True) -> Optional[Decimal]:
    raw = str(text or "").strip().replace("%", "").replace("$", "").replace(" ", "")
    if not raw:
        if needed:
            raise ChallengeError(f"{name} is missing.")
        return None
    try:
        value = parse_typed_number(raw)
    except (Unparseable, ValueError, InvalidOperation):
        value = None
    if value is None or not value.is_finite() or not low <= value <= high:
        raise ChallengeError(f"{name} must be a number from {low:g} to {high:g}.")
    return value


def start_casual(db: Session, player: Player, form: dict, started_on: date) -> Challenge:
    """A challenge with relaxed rules: a preset, or every figure set by the player."""
    _room_for_one(db, player)
    preset = CASUAL.get(str(form.get("preset") or ""), CASUAL["own"])
    own = preset is CASUAL["own"]
    pick = lambda key: form.get(key) if own else preset[key]
    size = number_from(form.get("size") or player.start_equity, "The account size", Decimal(100), Decimal(10_000_000))
    target = number_from(pick("target"), "The profit target", Decimal("0.5"), Decimal(100))
    loss = number_from(pick("max_loss"), "The most you may lose", Decimal("0.5"), Decimal(100))
    daily = number_from(pick("daily_loss"), "The daily limit", Decimal("0.1"), Decimal(100), needed=False)
    days = number_from(pick("min_days"), "The number of days", ZERO, Decimal(60), needed=False) or ZERO
    best = number_from(pick("best_day"), "The best-day share", Decimal(10), Decimal(100), needed=False)
    rules = rulebook.casual_rules(size, target, loss, daily, int(days), best)
    row = Challenge(
        player_id=player.id, mode="casual", origin="chosen", firm_name=preset["name"], program_name="Casual",
        size=size, scale=advice.right_scale(size, Decimal(player.start_equity)), started_on=started_on, status="running",
        rules=_snapshot(rules, CASUAL_CLOCK, (), None, True),
    )
    db.add(row)
    db.commit()
    return row


def start_day(rec: Records, choice: str, typed: str = "") -> date:
    """The first day that counts: today, this week, all saved trades, or a date."""
    if choice == "today":
        return rec.today
    if choice == "all":
        return min((leg.opened.date() for leg in rec.book.legs), default=rec.today) - timedelta(days=1)
    if choice == "date":
        try:
            day = date.fromisoformat(typed)
        except ValueError:
            raise ChallengeError("Pick the day to start from.") from None
        if day > rec.today:
            raise ChallengeError("That day has not come yet.")
        return day
    return services.monday_of(rec.today)


# ---------------------------------------------------------------------------
# Following one
# ---------------------------------------------------------------------------

@dataclass
class View:
    row: Challenge
    report: Optional[Report]  # None when only the written-down result is left
    result: dict
    firm: Optional[Firm] = None
    program: Optional[Program] = None
    size: Optional[Size] = None
    next_stage: Optional[Stage] = None
    changes: list[tuple[str, str]] = field(default_factory=list)  # the rule then, the rule now
    odds: Optional[advice.Odds] = None

    @property
    def status(self) -> str:
        return self.row.status

    @property
    def label(self) -> str:
        return STATUS[self.row.status]

    @property
    def title(self) -> str:
        if self.row.mode == "casual":
            return f"{self.row.firm_name}, {rulebook.short_usd(self.row.size)}"
        return f"{self.row.firm_name} {rulebook.short_usd(self.row.size)}"

    @property
    def subtitle(self) -> str:
        if self.row.mode == "casual":
            return "Casual rules"
        plan, stage = self.row.program_name, self.row.stage_name
        return stage if stage.lower().startswith(plan.lower()) else f"{plan}, {stage}"

    @property
    def funded(self) -> bool:
        return not any(rule["k"] == "target" for rule in self.row.rules["rules"])

    @property
    def proof(self) -> str:
        """How sure the result is: what stands behind it."""
        if self.row.proof_checked_at:
            return "real"
        if self.row.proof_path:
            return "picture"
        return self.result.get("level", "")


PROOF = {
    "real": "Real result, checked",
    "picture": "Real result, not checked yet",
    "measured": "Simulated, every rule measured",
    "declared": "Simulated, partly on your word",
    "open": "Not settled",
    "": "",
}


def _covered(row: Challenge, report: Report, book: Ledger) -> tuple[list[str], list[str]]:
    """The answers that still stand: given after the last trade the challenge now counts."""
    last = report.finished or max((leg.closed or leg.opened for leg in book.legs), default=datetime.min)
    yes, no = [], []
    for kind, answer in (row.said or {}).items():
        if datetime.fromisoformat(answer["upto"]) >= last:
            (yes if answer["ok"] else no).append(kind)
    return yes, no


def evaluate(rec: Records, row: Challenge, with_odds: bool = False) -> View:
    """Where a challenge stands, from the trades saved now."""
    stored = row.result or {}
    if stored.get("frozen"):
        return _dress(View(row, None, stored))
    snap = row.rules
    simple = bool(snap.get("simple"))
    settings = dict(scale=Decimal(row.scale), markets=snap.get("markets") or (), today=rec.today, simple=simple)
    report = challenge.run(rec.whole, snap["rules"], snap["clock"], Decimal(row.size), row.started_on, **settings)
    until = report.finished.date() if report.finished else None
    missing = [] if simple else gaps(rec, row.started_on, until)
    yes, no = _covered(row, report, rec.whole)
    if missing or yes or no:
        report = challenge.run(rec.whole, snap["rules"], snap["clock"], Decimal(row.size), row.started_on,
                               gaps=missing, said=yes, denied=no, **settings)
    view = _dress(View(row, report, result_of(report)))
    if with_odds and row.status in ("running", "met") and report.verdict == "running":
        view.odds = advice.odds(rec.whole, snap["rules"], snap["clock"], Decimal(row.scale), snap.get("markets") or (), report)
    return view


def _dress(view: View) -> View:
    """Add what the rulebook says today: the next stage, and rules that changed since."""
    row = view.row
    firm = rulebook.firm(row.firm_id)
    program = firm.program(row.program_id) if firm else None
    if program is None:
        return view
    size = program.size_of(row.size)
    view.firm, view.program, view.size, view.next_stage = firm, program, size, program.after(row.stage_id)
    stage = program.stage(row.stage_id)
    if size and stage:
        now = {(r["k"], r["name"]): r["text"] for r in rulebook.rules_for(firm, program, stage, size)}
        then = {(r["k"], r["name"]): r["text"] for r in row.rules["rules"]}
        for key in dict.fromkeys([*then, *now]):
            if then.get(key) != now.get(key):
                view.changes.append((then.get(key) or "No such rule.", now.get(key) or "The rule is gone."))
    return view


def result_of(report: Report) -> dict:
    """The answer as written down: enough for a list, a profile, and a reader after the trades are gone."""
    plain = lambda value: None if value is None else str(value.quantize(Decimal("0.01")))
    return {
        "verdict": report.verdict, "level": report.level, "pnl": plain(report.pnl), "target": plain(report.target),
        "needed": plain(report.needed), "progress": report.progress, "days": sum(1 for d in report.days if d.trades),
        "trades": report.trades, "wins": report.wins, "best_day": plain(report.best_day), "worst_day": plain(report.worst_day),
        "drawdown": plain(report.drawdown), "room": plain(report.room),
        "finished": report.finished.isoformat() if report.finished else None,
        "asks": len(report.asks), "opens": len(report.opens),
        "met": [{"name": c.name, "detail": c.detail} for c in report.checks if c.state in ("met", "held", "said")],
        "ended_by": None if report.ended_by is None else {
            "name": report.ended_by.name, "rule": report.ended_by.rule, "detail": report.ended_by.detail,
            "when": report.ended_by.when.isoformat() if report.ended_by.when else None,
        },
    }


def refresh(db: Session, player: Player, rec: Optional[Records] = None) -> list[tuple[Challenge, str]]:
    """Write down where each of the player's challenges stands. Returns those that changed, with the old status."""
    rows = list(db.scalars(select(Challenge).where(Challenge.player_id == player.id, Challenge.status != "stopped")))
    if not rows:
        return []
    rec = rec or records(db, player)
    changed = []
    for row in rows:
        if over_before(row, rec.since):
            continue
        view = evaluate(rec, row)
        if view.report is None:
            continue
        if _write(row, view):
            changed.append((row, view.result["verdict"]))
    if db.dirty:
        db.commit()
    return changed


def _write(row: Challenge, view: View) -> bool:
    verdict = view.report.verdict
    if row.result != view.result:
        row.result = view.result
    finished = view.report.finished.date() if view.report.finished and verdict != "running" else None
    if row.finished_on != finished:
        row.finished_on = finished
    if row.status == verdict:
        return False
    if verdict not in FINISHED:
        row.seen_at = None
    row.status = verdict
    return True


def views(db: Session, rec: Records, with_odds: bool = False) -> list[View]:
    """All of a player's challenges as they stand now, newest first. Statuses are kept in step."""
    out = []
    for row in db.scalars(select(Challenge).where(Challenge.player_id == rec.player.id).order_by(Challenge.id.desc())):
        if over_before(row, rec.since):
            continue
        view = evaluate(rec, row, with_odds)
        if view.report is not None and row.status != "stopped":
            _write(row, view)
        out.append(view)
    if db.dirty:
        db.commit()
    return out


def own(db: Session, player: Player, challenge_id: int) -> Challenge:
    row = db.get(Challenge, challenge_id)
    if row is None or row.player_id != player.id:
        raise LookupError("no such challenge")
    return row


def answer(db: Session, rec: Records, row: Challenge, answers: dict[str, bool]) -> View:
    """Keep the player's answers. They stand for the trades the challenge counts now."""
    view = evaluate(rec, row)
    if view.report is None or row.status == "stopped":
        raise ChallengeError("This challenge is over.")
    asked = {c.kind for c in view.report.checks if c.state in ("ask", "said", "open", "failed")}
    last = view.report.finished or max((leg.closed or leg.opened for leg in rec.whole.legs), default=datetime.min)
    said = dict(row.said or {})
    for kind, ok in answers.items():
        if kind in asked:
            said[kind] = {"ok": bool(ok), "upto": last.isoformat(), "on": rec.today.isoformat()}
    row.said = said
    view = evaluate(rec, row)
    _write(row, view)
    db.commit()
    return view


def stop(db: Session, row: Challenge) -> None:
    row.status = "stopped"
    db.commit()


def put_on_profile(db: Session, row: Challenge, on: bool = True) -> None:
    if on and row.status != "passed":
        raise ChallengeError("Only a passed challenge goes on the profile.")
    row.on_profile = on
    row.seen_at = row.seen_at or utcnow()
    db.commit()


def begin_next(db: Session, player: Player, view: View) -> Challenge:
    """The next stage, from the day after this one was passed: trades made since then count."""
    if view.status != "passed" or view.next_stage is None or view.size is None:
        raise ChallengeError("There is no next stage to start.")
    known = db.scalar(select(Challenge).where(
        Challenge.previous_id == view.row.id, Challenge.player_id == player.id, Challenge.status != "stopped"))
    if known:
        return known
    view.row.seen_at = view.row.seen_at or utcnow()
    return start(db, player, view.firm, view.program, view.size, view.row.finished_on + timedelta(days=1),
                 view.next_stage, Decimal(view.row.scale), "next", view.row)


def proof_mark(row: Challenge) -> str:
    """Tells one result picture from the next one sent in its place."""
    return hashlib.sha256((row.proof_path or "").encode()).hexdigest()[:16]


def check_proof(db: Session, viewer: Player, row: Challenge, looked: str) -> None:
    """Another player looked at the picture of the real result. `looked` marks the picture they saw,
    so one put in its place a moment before is never confirmed unseen."""
    if row.player_id == viewer.id:
        raise ChallengeError("Someone else has to look at it.")
    if not row.proof_path:
        raise ChallengeError("There is no picture yet.")
    if looked != proof_mark(row):
        raise ChallengeError("The picture was changed after you opened the page. Look at the new one first.")
    row.proof_by, row.proof_checked_at = viewer.id, utcnow()
    db.commit()


# ---------------------------------------------------------------------------
# What a player's trades already meet, and what would suit them
# ---------------------------------------------------------------------------

def _without_findings(player: Player) -> dict:
    return {"put_away": (player.prop_notes or {}).get("put_away", [])}


def _found_key(item: dict) -> str:
    return f"{item['firm']}/{item['program']}/{item['size']}/{item['started']}"


def study(db: Session, player: Player, rec: Optional[Records] = None) -> dict:
    """Work out what the saved trades already meet and what suits them, once per change of the trades."""
    rec = rec or records(db, player)
    notes, key = player.prop_notes or {}, rec.key
    if notes.get("key") == key:
        return notes
    notes = {**_without_findings(player), "key": key, "found": _find(rec), "fits": [
        _fit_json(f) for f in advice.recommend(rec.book, rec.equity, rec.today)
    ]}
    player.prop_notes = notes
    db.commit()
    return notes


def studied(rec: Records) -> bool:
    return (rec.player.prop_notes or {}).get("key") == rec.key


def _find(rec: Records) -> list[dict]:
    """Challenges whose goals the saved trades reach, begun at the start of a week or with the first trade."""
    legs = rec.book.legs
    if rec.book.closed_count < 2:
        return []
    first = min(leg.opened for leg in legs).date()
    days = sorted({first, *(services.monday_of(leg.opened.date()) for leg in legs)} - {services.monday_of(first)} | {first}, reverse=True)
    rises = {day: _best_rise(rec, day) for day in days}
    found = []
    for firm in rulebook.firms().values():
        if firm.status != "open":
            continue
        for program in firm.programs:
            if not program.tests:
                continue
            size = program.size_near(rec.equity)
            scale = advice.right_scale(size.size, rec.equity)
            rules = rulebook.rules_for(firm, program, program.first, size)
            target = next((r.get("amount") for r in rules if r["k"] == "target"), None)
            if not target:
                continue
            for day in days:
                if rises[day] * scale < Decimal(target):
                    continue
                report = challenge.run(rec.book, rules, program.clock, size.size, day, scale, program.markets, today=rec.today)
                if report.verdict not in ("met", "passed") or report.opens:
                    continue
                found.append({
                    "firm": firm.id, "program": program.id, "size": str(size.size), "scale": str(scale),
                    "started": day.isoformat(), "finished": report.finished.date().isoformat(),
                    "verdict": report.verdict, "asks": len(report.asks), "pnl": str(report.pnl.quantize(Decimal("0.01"))),
                    "days": sum(1 for d in report.days if d.trades), "hard": float(Decimal(target) / size.size),
                })
                break
    found.sort(key=lambda f: (f["verdict"] != "passed", f["asks"] > 3, -f["hard"], f["asks"], f["firm"]))
    return found


def _best_rise(rec: Records, day: date) -> Decimal:
    total = best = ZERO
    for at, amount in sorted((m for leg in rec.book.legs if leg.opened.date() >= day for m in leg.moves), key=lambda m: m[0]):
        total += amount
        best = max(best, total)
    return best


def _fit_json(fit: advice.Fit) -> dict:
    return {
        "firm": fit.firm.id, "program": fit.program.id, "size": str(fit.size.size), "scale": str(fit.scale), "level": fit.level,
        "points": [[p.good, p.text, p.fix] for p in fit.points],
        "starts": [fit.starts.reached, fit.starts.failed, fit.starts.unfinished],
    }


@dataclass
class Offer:
    """A finding or a fit, joined with the rulebook for showing."""
    firm: Firm
    program: Program
    size: Size
    data: dict

    @property
    def key(self) -> str:
        return _found_key(self.data) if "started" in self.data else f"{self.firm.id}/{self.program.id}/{self.size.size}"

    @property
    def why(self) -> list[tuple[str, str]]:
        return [(text, fix) for good, text, fix in self.data.get("points", ()) if good]

    @property
    def problems(self) -> list[tuple[str, str]]:
        return [(text, fix) for good, text, fix in self.data.get("points", ()) if not good]

    @property
    def label(self) -> str:
        return advice.FITS.get(self.data.get("level", ""), "")


def _offer(data: dict) -> Optional[Offer]:
    firm = rulebook.firm(data["firm"])
    program = firm.program(data["program"]) if firm else None
    size = program.size_of(data["size"]) if program else None
    return Offer(firm, program, size, data) if size else None


def found(db: Session, player: Player) -> list[Offer]:
    """The notices to show: met by the trades, not followed already, not put away."""
    notes = player.prop_notes or {}
    away = set(notes.get("put_away", ()))
    known = {(row.firm_id, row.program_id) for row in db.scalars(
        select(Challenge).where(Challenge.player_id == player.id, Challenge.status != "stopped"))}
    out = []
    for item in notes.get("found", ()):
        if _found_key(item) in away or (item["firm"], item["program"]) in known:
            continue
        offer = _offer(item)
        if offer:
            out.append(offer)
    return out


def fits(player: Player) -> list[Offer]:
    return [offer for item in (player.prop_notes or {}).get("fits", ()) if (offer := _offer(item))]


def put_away(db: Session, player: Player) -> None:
    """Hide what was found so far. Only a challenge met later brings the notice back."""
    notes = dict(player.prop_notes or {})
    notes["put_away"] = sorted({*notes.get("put_away", ()), *(_found_key(f) for f in notes.get("found", ()))})[-400:]
    player.prop_notes = notes
    db.commit()


def take_found(db: Session, player: Player, key: str) -> Challenge:
    """Make a record of a challenge the trades already meet, from the day it was found to start."""
    offer = next((o for o in found(db, player) if o.key == key), None)
    if offer is None:
        raise ChallengeError("Your trades changed since. Look again.")
    return start(db, player, offer.firm, offer.program, offer.size, date.fromisoformat(offer.data["started"]),
                 None, Decimal(offer.data["scale"]), "found")


# ---------------------------------------------------------------------------
# The profile
# ---------------------------------------------------------------------------

@dataclass
class Milestone:
    name: str
    detail: str
    day: Optional[date] = None  # None: not reached yet
    have: int = 0
    need: int = 0


@dataclass
class Profile:
    player: Player
    rec: Records
    b: analysis.Breakdown
    weeks: list[tuple[Week, Optional[Decimal]]]
    curve: list[tuple[date, Decimal]]  # the account's change at the end of each trading day
    best_day: Optional[tuple[date, Decimal]]
    worst_day: Optional[tuple[date, Decimal]]
    best_week: Optional[tuple[Week, Decimal]]
    milestones: list[Milestone]
    challenges: list[View]

    @property
    def shown(self) -> list[View]:
        return [v for v in self.challenges if v.row.on_profile]

    @property
    def finished(self) -> list[View]:
        return [v for v in self.challenges if v.status in FINISHED]


def profile(db: Session, player: Player, season: services.SeasonData) -> Profile:
    rec = records(db, player, season.ctx)
    legs = [leg for leg in rec.book.legs if leg.closed is not None]
    first = max(min((leg.opened.date() for leg in legs), default=rec.today), rec.since or date.min)
    b = analysis.analyse(rec.paired, first, max(rec.today, max((f.closing_time.date() for f in rec.fills), default=rec.today)),
                         rec.equity, None, rec.orders)
    days: dict[date, Decimal] = {}
    for leg in rec.book.legs:
        for at, amount in leg.moves:
            days[at.date()] = days.get(at.date(), ZERO) + amount
    curve, total = [], ZERO
    for day in sorted(days):
        total += days[day]
        curve.append((day, total))
    seasons = season.summary.players.get(player.id)
    returns = [
        (week, seasons.chain[index].return_pct if seasons and index < len(seasons.chain) else None)
        for index, week in enumerate(season.ctx.weeks) if season.ctx.plays(player.id, week)
    ]
    named = [(w, r) for w, r in returns if r is not None]
    return Profile(
        player, rec, b, returns, curve,
        max(days.items(), key=lambda d: d[1], default=None), min(days.items(), key=lambda d: d[1], default=None),
        max(named, key=lambda w: w[1], default=None), _milestones(rec, b, returns), views(db, rec),
    )


def _milestones(rec: Records, b: analysis.Breakdown, weeks: Sequence[tuple[Week, Optional[Decimal]]]) -> list[Milestone]:
    """Points on the way that say something about trading well, each with the day it was reached."""
    trips = b.trips
    out = []

    def counted(name: str, detail: str, need: int, reached: Sequence[date]) -> None:
        done = len(reached) >= need
        out.append(Milestone(name, detail, reached[need - 1] if done else None, min(len(reached), need), need))

    closes = [t.closed_at.date() for t in trips]
    for need in (10, 50, 100, 250):
        if need == 10 or len(closes) >= need // 5:
            counted(f"{need} closed trades", "Enough to say something about how you trade." if need == 50 else "Counted from your saved orders.",
                    need, closes)
    run: list[date] = []
    best: list[date] = []
    for trip in trips:
        run = [*run, trip.closed_at.date()] if trip.risk is not None else []
        best = run if len(run) > len(best) else best
    counted("20 trades in a row with a stop", "Every one had its stop on the chart.", 20, best)
    green: list[date] = []
    longest: list[date] = []
    for week, value in weeks:
        green = [*green, week.week_end] if value is not None and value > 0 else []
        longest = green if len(green) > len(longest) else longest
    counted("Three winning weeks in a row", "Weeks that ended above where they began.", 3, longest)
    steady: list[date] = []
    top: list[date] = []
    limit = rec.equity * Decimal("0.02")
    by_day: dict[date, Decimal] = {}
    for leg in rec.book.legs:
        for at, amount in leg.moves:
            by_day[at.date()] = by_day.get(at.date(), ZERO) + amount
    for day in sorted(by_day):
        steady = [*steady, day] if by_day[day] > -limit else []
        top = steady if len(steady) > len(top) else top
    counted("20 trading days without losing 2%", f"No day lost {usd(limit)} or more.", 20, top)
    counted("Four weeks that add up", "Saved trades and the account agreed to the cent.", 4,
            [w.week_end for w in rec.playing if (s := rec.subs.get(w.id)) and s.finished and s.reconciled])
    return sorted(out, key=lambda m: (m.day is None, m.day or date.max, -m.have / m.need if m.need else 0))
