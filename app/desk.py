"""The trading desk (the LARP style): everything it shows and every command it answers.

Nothing here is invented. The tape, positions, limits and statistics are the player's saved
orders, the clocks are the exchanges' published hours, the calendar is the official one the
challenge rules use, the execution log is what the app wrote down when it happened, and the
diagnostics are measured on the server as the page is made. The one simulation, the market
feed, runs in the browser (static/desk.js), starts from the player's own last fill, and says
SIM on its face; nothing it does reaches this module or the database.
"""
from __future__ import annotations

import difflib
import statistics
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as clock_time, timedelta
from decimal import Decimal
from functools import cached_property
from typing import Any, Callable, Iterator, Optional, Sequence
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import challenges, changes, extraction, finder, instruments, memory, present, rulebook, scoring, services
from .config import get_settings
from .models import Capture, Challenge, Extraction, Player, StoredPicture, Submission, Trade, TradeChange, utcnow

ZERO = Decimal(0)
STARTED = time.time()  # when this server process came up


# ---------------------------------------------------------------------------
# Session clocks: the exchanges' regular hours
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Exchange:
    key: str
    name: str
    zone: str
    hours: tuple[tuple[str, str], ...]  # local opening and closing, Monday to Friday
    overnight: bool = False  # opens the evening before (CME Globex)


EXCHANGES = (
    Exchange("NYSE", "New York", "America/New_York", (("09:30", "16:00"),)),
    Exchange("CME", "Globex futures", "America/Chicago", (("17:00", "16:00"),), overnight=True),
    Exchange("LSE", "London", "Europe/London", (("08:00", "16:30"),)),
    Exchange("XETR", "Frankfurt", "Europe/Berlin", (("09:00", "17:30"),)),
    Exchange("TSE", "Tokyo", "Asia/Tokyo", (("09:00", "11:30"), ("12:30", "15:30"))),
    Exchange("HKEX", "Hong Kong", "Asia/Hong_Kong", (("09:30", "12:00"), ("13:00", "16:00"))),
    Exchange("ASX", "Sydney", "Australia/Sydney", (("10:00", "16:00"),)),
)


@dataclass
class Clock:
    exchange: Exchange
    local: datetime
    open: bool
    until: datetime  # the next opening or closing
    spans: list[tuple[float, float]]  # today's open hours on the player's clock, as start and width out of 1440

    @property
    def left(self) -> str:
        return wait(self.until - self.local)


def wait(gap: timedelta) -> str:
    minutes = max(0, int(gap.total_seconds() // 60))
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def _sessions(exchange: Exchange, around: date) -> Iterator[tuple[datetime, datetime]]:
    zone = ZoneInfo(exchange.zone)
    for step in range(-2, 6):
        day = around + timedelta(days=step)
        if day.weekday() > 4:
            continue
        for start, end in exchange.hours:
            opens = day - timedelta(days=1) if exchange.overnight else day
            yield (datetime.combine(opens, clock_time.fromisoformat(start), zone),
                   datetime.combine(day, clock_time.fromisoformat(end), zone))


def clocks(now: datetime, zone: str) -> list[Clock]:
    """Every exchange as it stands: open or shut, until when, and today's hours on the player's clock."""
    here = now.astimezone(ZoneInfo(zone))
    midnight = here.replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for exchange in EXCHANGES:
        local = now.astimezone(ZoneInfo(exchange.zone))
        hours = list(_sessions(exchange, local.date()))
        running = next((s for s in hours if s[0] <= now < s[1]), None)
        until = running[1] if running else min(s[0] for s in hours if s[0] > now)
        spans = []
        for start, end in hours:
            first = max(0.0, (start - midnight).total_seconds() / 60)
            last = min(1440.0, (end - midnight).total_seconds() / 60)
            if last > first:
                spans.append((round(first, 1), round(last - first, 1)))
        out.append(Clock(exchange, local, running is not None, until, spans))
    return out


# ---------------------------------------------------------------------------
# What a desk shows
# ---------------------------------------------------------------------------

PANES = {
    "tape": ("Blotter", "Your last fills, newest first"),
    "positions": ("Positions", "What is still open in your saved orders"),
    "risk": ("Risk limits", "Each challenge you follow, against its limits"),
    "feed": ("Market feed", "A simulated market around your last fill"),
    "sessions": ("Sessions", "Which exchanges are open"),
    "stats": ("Desk statistics", "Your closed trades in figures"),
    "hours": ("P&L by hour", "When in the day you make and lose money"),
    "log": ("Execution log", "What the app did, as it happened"),
    "calendar": ("Calendar", "The next large US releases"),
    "system": ("System", "The server, measured now"),
}
WIDE = ("tape", "log", "feed")  # panes that take two columns where there are three


@dataclass
class Print:
    """One line of the tape."""
    fill: Trade
    player: Player
    money: Optional[Decimal]  # what it realised; None when it only opened
    out: bool = False  # outside the week's market, so not scored (app/voting.py)

    @property
    def symbol(self) -> str:
        return instruments.bare(self.fill.symbol)


@dataclass
class Event:
    at: datetime
    source: str  # INGEST | READER | BOOK | EDIT | RISK
    text: str
    tone: str = ""  # pos | neg | warn
    href: str = ""


@dataclass
class Reading:
    name: str
    value: str
    state: str = "ok"  # ok | warn | bad


@dataclass
class Figures:
    """Statistics over closed trades. A ratio that needs more trades than there are stays None."""
    count: int
    net: Decimal
    wins: int
    expectancy: Decimal
    deviation: Optional[Decimal] = None
    payoff: Optional[Decimal] = None
    factor: Optional[Decimal] = None
    drawdown: Decimal = ZERO
    recovery: Optional[Decimal] = None
    var95: Optional[Decimal] = None  # the loss 19 of 20 trades stayed above
    losing_run: int = 0
    fees: Decimal = ZERO
    held: Optional[timedelta] = None

    ENOUGH = 20  # trades before the 1-in-20 loss means anything


def figures(legs: Sequence[Any]) -> Optional[Figures]:
    done = sorted((leg for leg in legs if leg.closed), key=lambda leg: leg.closed)
    if not done:
        return None
    nets = [leg.net for leg in done]
    won, lost = [n for n in nets if n > 0], [n for n in nets if n < 0]
    out = Figures(len(nets), sum(nets, ZERO), len(won), sum(nets, ZERO) / len(nets))
    if len(nets) > 1:
        out.deviation = statistics.stdev(nets)
    if won and lost:
        out.payoff = (sum(won) / len(won)) / -(sum(lost) / len(lost))
        out.factor = sum(won) / -sum(lost)
    balance = peak = ZERO
    run = 0
    for net in nets:
        balance += net
        peak = max(peak, balance)
        out.drawdown = max(out.drawdown, peak - balance)
        run = run + 1 if net < 0 else 0
        out.losing_run = max(out.losing_run, run)
    if out.drawdown:
        out.recovery = out.net / out.drawdown
    if len(nets) >= Figures.ENOUGH:
        out.var95 = sorted(nets)[max(0, len(nets) // 20 - 1)]
    out.fees = sum((leg.trip.commission for leg in done), ZERO)
    held = [leg.trip.held for leg in done if leg.trip.held is not None]
    out.held = statistics.median(held) if held else None
    return out


# The smallest price step of what players trade, for the simulated feed.
_TICK = {k: Decimal(v) for k, v in {
    "NQ": "0.25", "MNQ": "0.25", "ES": "0.25", "MES": "0.25", "YM": "1", "MYM": "1", "RTY": "0.1", "M2K": "0.1",
    "CL": "0.01", "MCL": "0.01", "NG": "0.001", "GC": "0.1", "MGC": "0.1", "SI": "0.005", "SIL": "0.005", "HG": "0.0005",
    "6E": "0.00005", "M6E": "0.0001", "6B": "0.0001", "6A": "0.00005", "6J": "0.0000005", "BTC": "5", "MBT": "5",
    "ETH": "0.5", "MET": "0.5", "ZN": "0.015625", "ZB": "0.03125", "FDAX": "1", "FDXM": "1", "FESX": "1",
}.items()}


def tick_of(symbol: str, price: Decimal) -> Decimal:
    known = _TICK.get(instruments.root(symbol) or "")
    if known:
        return known
    for floor, tick in (("1000", "0.5"), ("20", "0.01"), ("2", "0.001"), ("0.1", "0.00005")):
        if price >= Decimal(floor):
            return Decimal(tick)
    return Decimal("0.000001")


@dataclass
class Instrument:
    symbol: str
    price: Decimal  # the player's own last fill
    tick: Decimal
    point: Decimal
    at: datetime

    @property
    def places(self) -> int:
        return max(0, -self.tick.normalize().as_tuple().exponent)


@dataclass
class Desk:
    """One page's desk. Each part is read the first time a pane asks for it."""
    db: Session
    base: dict  # what every page has (main.shell)
    viewer: Any
    now: datetime = field(default_factory=utcnow)

    @cached_property
    def player(self) -> Player:
        return self.db.get(Player, self.viewer.id)

    @cached_property
    def rec(self) -> challenges.Records:
        return challenges.records(self.db, self.player, self.base["ctx"])

    @property
    def zone(self) -> str:
        return self.rec.book.zone

    @cached_property
    def clocks(self) -> list[Clock]:
        return clocks(self.now, self.zone)

    @cached_property
    def minute(self) -> int:
        here = self.now.astimezone(ZoneInfo(self.zone))
        return here.hour * 60 + here.minute

    # ---- Orders -------------------------------------------------------------------------------

    def _prints(self, player: Player, fills: Sequence[Trade]) -> list[Print]:
        closures = scoring.pair_fifo(fills)
        return [Print(f, player, scoring.realised_pnl(f, closures.get(i)) if i in closures or f.pnl is not None else None)
                for i, f in enumerate(fills)]

    @cached_property
    def prints(self) -> list[Print]:
        return self._prints(self.player, self.rec.fills)[::-1]

    @cached_property
    def battle_tape(self) -> list[Print]:
        """This week's saved fills of everyone in the battle, newest first."""
        week = self.base["ctx"].current
        out = []
        for player in self.base["playing"]:
            out += self._prints(player, services.player_fills(self.db, player.id, [week.id]))
        for p in out:
            p.out = bool(self.base["data"].book.standing(p.fill.symbol, week.week_start))
        return sorted(out, key=lambda p: (p.fill.closing_time, p.fill.id), reverse=True)

    @cached_property
    def open_legs(self) -> list[Any]:
        return [leg for leg in self.rec.book.legs if leg.closed is None]

    @cached_property
    def figures(self) -> Optional[Figures]:
        return figures(self.rec.book.legs)

    @cached_property
    def days(self) -> dict[date, Decimal]:
        """Closed P&L by day of closing, on the clock of the charts."""
        out: dict[date, Decimal] = {}
        for leg in self.rec.book.legs:
            if leg.closed:
                out[leg.closed.date()] = out.get(leg.closed.date(), ZERO) + leg.net
        return dict(sorted(out.items()))

    @property
    def week_pnl(self) -> Optional[Decimal]:
        week = self.base["ctx"].current
        inside = [v for d, v in self.days.items() if week.week_start <= d <= week.week_end]
        return sum(inside, ZERO) if inside else None

    @cached_property
    def hours(self) -> list[tuple[int, Decimal, int]]:
        """(hour, P&L, trades) for each hour of the day a closed trade was opened in."""
        out: dict[int, list] = {}
        for leg in self.rec.book.legs:
            if leg.closed and not leg.trip.open_unknown:
                slot = out.setdefault(leg.opened.hour, [ZERO, 0])
                slot[0] += leg.net
                slot[1] += 1
        return [(hour, slot[0], slot[1]) for hour, slot in sorted(out.items())]

    @property
    def hour_bars(self) -> list[dict]:
        """The hours as bars around a middle line, for a 240 by 72 drawing."""
        most = max((abs(v) for _, v, _ in self.hours), default=ZERO)
        if not most:
            return []
        return [{"x": hour * 10 + 1, "y": round(36 - float(v / most) * 33, 1) if v > 0 else 36,
                 "h": max(1.0, round(abs(float(v / most)) * 33, 1)), "tone": "pos" if v > 0 else "neg",
                 "label": f"{hour:02d}:00, {present.money(v)}, {present.plural(n, 'trade')}"} for hour, v, n in self.hours]

    # ---- Challenges ---------------------------------------------------------------------------

    @cached_property
    def followed(self) -> list[challenges.View]:
        rows = self.db.scalars(select(Challenge).where(
            Challenge.player_id == self.player.id, Challenge.status.in_(("running", "met"))).order_by(Challenge.id.desc()).limit(6))
        return [v for v in (challenges.evaluate(self.rec, row) for row in rows) if v.report is not None]

    @property
    def tightest(self) -> Optional[challenges.View]:
        """The followed challenge with the least room left before its limit."""
        with_room = [v for v in self.followed if v.report.room is not None]
        return min(with_room, key=lambda v: v.report.room / (v.report.room_full or 1), default=None)

    # ---- The market feed starts from what was really traded -------------------------------------

    @cached_property
    def instruments(self) -> list[Instrument]:
        out: dict[str, Instrument] = {}
        for p in self.prints:
            if p.symbol not in out and p.fill.fill_price and p.fill.fill_price > 0:
                price = Decimal(p.fill.fill_price)
                out[p.symbol] = Instrument(p.symbol, price, tick_of(p.symbol, price), instruments.point_value(p.symbol), p.fill.closing_time)
            if len(out) == 6:
                break
        return list(out.values())

    # ---- What happened --------------------------------------------------------------------------

    def events(self, limit: int = 40) -> list[Event]:
        """The app's own record of this player's data, newest first."""
        db, me = self.db, self.player.id
        out: list[Event] = []
        captures = db.execute(
            select(Capture, StoredPicture).join(Submission, Capture.submission_id == Submission.id)
            .outerjoin(StoredPicture, Capture.picture_id == StoredPicture.id)
            .where(Submission.player_id == me, Capture.frame_index.is_(None)).order_by(Capture.uploaded_at.desc()).limit(limit))
        for capture, picture in captures:
            name = (picture.filename if picture else "") or f"capture {capture.id}"
            out.append(Event(capture.uploaded_at, "INGEST", f"{name} received, {capture.sha256[:8]}",
                             href=f"/pictures/{picture.id}" if picture else ""))
        passes = db.execute(
            select(Extraction.created_at, Extraction.pass_no, Extraction.model, Extraction.raw_json, Capture.picture_id)
            .join(Capture, Extraction.capture_id == Capture.id).join(Submission, Capture.submission_id == Submission.id)
            .where(Submission.player_id == me).order_by(Extraction.created_at.desc()).limit(limit))
        for at, pass_no, model, raw, picture_id in passes:
            failed = isinstance(raw, dict) and raw.get("_failed")
            rows = sum(len(v) for k, v in raw.items() if k.endswith("rows") and isinstance(v, list)) if isinstance(raw, dict) else 0
            screen = memory.SCREENS.get(raw.get("screen_type", ""), "picture") if isinstance(raw, dict) else "picture"
            found = "no answer" if failed else f"{screen.lower()}, {present.plural(rows, 'row')}" if rows else screen.lower()
            out.append(Event(at, "READER", f"pass {pass_no} {model}: {found}", "neg" if failed else "",
                             f"/pictures/{picture_id}" if picture_id else ""))
        numbers = {w.id: services.week_number(self.base["ctx"].season, w) for w in self.base["ctx"].weeks}
        for line in db.scalars(select(TradeChange).where(TradeChange.player_id == me)
                               .order_by(TradeChange.created_at.desc()).limit(limit)):
            kind = changes.KINDS.get(line.kind, line.kind)
            out.append(Event(line.created_at, "EDIT", f"{kind}: {line.label}" if line.label else kind,
                             "warn" if line.undone_at is None else "", "/changes"))
        for sub in db.scalars(select(Submission).where(Submission.player_id == me, Submission.confirmed_at.is_not(None))
                              .order_by(Submission.confirmed_at.desc()).limit(limit)):
            count = db.scalar(select(func.count(Trade.id)).where(Trade.submission_id == sub.id))
            out.append(Event(sub.confirmed_at, "BOOK", f"week {numbers.get(sub.week_id, '')} saved, {present.plural(count, 'order')}, "
                             + ("reconciled" if sub.reconciled else "equity not explained"), "pos" if sub.reconciled else "warn",
                             f"/week/{sub.week.week_start}"))
        for row in db.scalars(select(Challenge).where(Challenge.player_id == me).order_by(Challenge.id.desc()).limit(limit)):
            out.append(Event(row.created_at, "RISK", f"following {row.firm_name} {rulebook.short_usd(row.size)}", href=f"/challenges/{row.id}"))
        aware = [e for e in out if e.at is not None]
        for e in aware:
            if e.at.tzinfo is None:  # SQLite hands times back without their zone
                e.at = e.at.replace(tzinfo=ZoneInfo("UTC"))
        return sorted(aware, key=lambda e: e.at, reverse=True)[:limit]

    def releases(self, limit: int = 5) -> list[tuple[datetime, str, str]]:
        """(when on the charts' clock, what, how long until) for the next large US releases."""
        here = self.now.astimezone(ZoneInfo(self.zone)).replace(tzinfo=None)
        coming = rulebook.releases_between(here, here + timedelta(days=60), self.zone)[:limit]
        return [(at, name, wait(at - here)) for at, name in coming]

    # ---- The server ----------------------------------------------------------------------------

    @cached_property
    def system(self) -> list[Reading]:
        settings = get_settings()
        began = time.perf_counter()
        self.db.execute(text("SELECT 1"))
        trip = (time.perf_counter() - began) * 1000
        providers = [name for name, key, model in (("gemini", settings.gemini_api_key, settings.gemini_model),
                                                   ("groq", settings.groq_api_key, settings.groq_model)) if key and model]
        out = [
            Reading("Database", f"{trip:.1f} ms round trip", "ok" if trip < 150 else "warn"),
            Reading("Server up", wait(timedelta(seconds=time.time() - STARTED))),
            Reading("Pictures kept in", "Cloudflare R2" if settings.storage_backend == "s3" else "this server's disk"),
        ]
        for name, left, cap in services.shared_budget(self.db, settings, providers):
            out.append(Reading(f"{name} readings", f"{left} of {cap} left today", "ok" if left > cap // 5 else "warn" if left else "bad"))
        if not providers:
            out.append(Reading("Readers", "none set up", "bad"))
        read = max((f.researched for f in rulebook.firms().values() if f.researched), default=None)
        out += [
            Reading("Reader version", str(extraction.READER_VERSION)[:12]),
            Reading("Rule book", f"{len(rulebook.firms())} firms" + (f", read {present.day(read)}" if read else "")),
            Reading("Your archive", f"{present.plural(self.db.scalar(select(func.count(StoredPicture.id)).where(StoredPicture.player_id == self.player.id, StoredPicture.parent_id.is_(None))), 'picture')}, "
                                    f"{present.plural(len(self.rec.fills), 'order')}"),
        ]
        return out

    @property
    def healthy(self) -> bool:
        return all(r.state != "bad" for r in self.system)


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

@dataclass
class Line:
    text: str
    tone: str = ""  # pos | neg | warn | dim | head
    href: str = ""


@dataclass
class Answer:
    lines: list[Line] = field(default_factory=list)
    go: str = ""  # a page to open
    set: dict[str, str] = field(default_factory=dict)  # a choice this device keeps

    def say(self, text: str, tone: str = "", href: str = "") -> "Answer":
        self.lines.append(Line(text, tone, href))
        return self


PAGES = {
    "desk": "/desk", "week": "/", "submit": "/submit", "challenges": "/challenges", "firms": "/challenges/firms", "fit": "/challenges/fit", "breakdown": "/breakdown",
    "history": "/history", "market": "/market", "days": "/days", "pictures": "/pictures", "changes": "/changes", "appearance": "/appearance", "you": "/settings",
}
SHORT = {"p": "pos", "positions": "pos", "f": "fills", "tape": "fills", "trades": "trips", "t": "trips", "limits": "risk", "r": "risk",
         "status": "sys", "system": "sys", "diag": "sys", "sessions": "clock", "calendar": "cal", "news": "cal", "standings": "board",
         "chal": "challenges", "challenge": "challenges", "home": "week", "settings": "you", "pics": "pictures", "h": "help", "?": "help",
         "quit": "exit", "st": "stats", "firm": "firm", "open": "go", "cd": "go"}
COMMANDS: dict[str, tuple[str, str]] = {
    "pos": ("pos", "what is still open"),
    "fills": ("fills [symbol] [n]", "your last fills"),
    "trips": ("trips [symbol] [n]", "your last closed trades"),
    "pnl": ("pnl", "closed P&L, day by day"),
    "stats": ("stats", "expectancy, payoff, drawdown"),
    "risk": ("risk", "room left in each challenge"),
    "board": ("board", "the battle this week"),
    "vote": ("vote", "which market counts, and the vote"),
    "firm": ("firm <name or rule>", "prop firms by name or rule"),
    "find": ("find <words>", "search your pictures"),
    "order": ("order <id>", "open one order"),
    "clock": ("clock", "which exchanges are open"),
    "cal": ("cal", "the next large US releases"),
    "log": ("log [n]", "what the app did"),
    "sys": ("sys", "measure the server"),
    "feed": ("feed on|off", "the simulated market"),
    "go": ("go <page>", "open a page, or type its name"),
    "clear": ("clear", "empty this window"),
    "exit": ("exit", "leave the LARP style"),
}
MOST = 200  # characters of a command that are read


def _table(rows: Sequence[Sequence[str]], right: Sequence[int] = ()) -> list[str]:
    """Columns that line up in a monospaced face."""
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return ["  ".join(cell.rjust(w) if i in right else cell.ljust(w) for i, (cell, w) in enumerate(zip(row, widths))).rstrip()
            for row in rows]


def _wanted(words: Sequence[str], most: int = 40) -> tuple[str, int]:
    """The symbol and the count somebody typed, in either order."""
    count = next((int(w) for w in words if w.isdigit() and len(w) < 4), 10)
    symbol = next((w.upper() for w in words if not w.isdigit()), "")
    return symbol, max(1, min(most, count))


def _tone(value: Optional[Decimal]) -> str:
    return "" if not value else "pos" if value > 0 else "neg"


def run(desk: Desk, typed: str) -> Answer:
    """Answer one command. Every command only reads, apart from the two that change this device's look."""
    words = typed.strip()[:MOST].split()
    if not words:
        return Answer()
    name = words[0].lower().lstrip("/")
    name, rest = SHORT.get(name, name), words[1:]
    if name == "go" and rest:
        where = SHORT.get(rest[0].lower().strip("/"), rest[0].lower().strip("/"))
        if where in PAGES:
            return Answer(go=PAGES[where])
        return Answer().say(f"No page called {rest[0]}.", "warn").say("Pages: " + ", ".join(PAGES), "dim")
    if name in PAGES and not rest:
        return Answer(go=PAGES[name])
    answer = _ANSWERS.get(name)
    if answer is None:
        near = difflib.get_close_matches(name, [*COMMANDS, *PAGES], 1)
        out = Answer().say(f"Unknown command: {words[0][:40]}", "warn")
        return out.say(f"Did you mean {near[0]}?" if near else "Type help for the list.", "dim")
    return answer(desk, rest)


def _help(desk: Desk, rest: Sequence[str]) -> Answer:
    out = Answer()
    for line in _table([(usage, about) for usage, about in COMMANDS.values()]):
        out.say(line)
    return out.say("Pages: " + ", ".join(PAGES), "dim").say("Up arrow brings back the last command, Tab finishes a word.", "dim")


def _pos(desk: Desk, rest: Sequence[str]) -> Answer:
    if not desk.open_legs:
        return Answer().say("Flat. Nothing is open in your saved orders.", "dim")
    rows = [("SYMBOL", "SIDE", "QTY", "AVG", "OPENED")]
    rows += [(instruments.bare(leg.trip.symbol), leg.trip.side.upper(), present.number(leg.trip.size), present.price(leg.trip.entry_price),
              present.short_stamp(leg.opened)) for leg in desk.open_legs]
    return _printed(_table(rows, right=(2, 3)))


def _printed(lines: Sequence[str], tones: Sequence[str] = ()) -> Answer:
    out = Answer().say(lines[0], "head")
    for i, line in enumerate(lines[1:]):
        out.say(line, tones[i] if i < len(tones) else "")
    return out


def _fills(desk: Desk, rest: Sequence[str]) -> Answer:
    symbol, count = _wanted(rest)
    found = [p for p in desk.prints if symbol in p.symbol][:count]
    if not found:
        return Answer().say(f"No fills{f' in {symbol}' if symbol else ''} saved yet.", "dim")
    rows = [("TIME", "SIDE", "QTY", "SYMBOL", "PRICE", "P&L")]
    rows += [(present.short_stamp(p.fill.closing_time), p.fill.side.upper(), present.number(p.fill.qty), p.symbol,
              present.price(p.fill.fill_price), present.money(p.money) if p.money is not None else "") for p in found]
    out = _printed(_table(rows, right=(2, 4, 5)), [_tone(p.money) for p in found])
    for line, p in zip(out.lines[1:], found):
        line.href = f"/orders/{p.fill.id}"
    return out


def _trips(desk: Desk, rest: Sequence[str]) -> Answer:
    symbol, count = _wanted(rest)
    done = sorted((leg for leg in desk.rec.book.legs if leg.closed and symbol in instruments.bare(leg.trip.symbol)),
                  key=lambda leg: leg.closed, reverse=True)[:count]
    if not done:
        return Answer().say(f"No closed trades{f' in {symbol}' if symbol else ''} yet.", "dim")
    rows = [("CLOSED", "SYMBOL", "SIDE", "QTY", "HELD", "P&L")]
    rows += [(present.short_stamp(leg.closed), instruments.bare(leg.trip.symbol), leg.trip.side.upper(), present.number(leg.trip.peak),
              present.hold(leg.trip.held), present.money(leg.net)) for leg in done]
    return _printed(_table(rows, right=(3, 4, 5)), [_tone(leg.net) for leg in done])


def _pnl(desk: Desk, rest: Sequence[str]) -> Answer:
    days = list(desk.days.items())[-10:]
    if not days:
        return Answer().say("No closed trades yet.", "dim")
    most = max(abs(v) for _, v in days) or Decimal(1)
    rows = [("DAY", "P&L", "")] + [(present.day(d), present.money(v), "█" * max(1, int(abs(v) / most * 16)) if v else "") for d, v in days]
    out = _printed(_table(rows, right=(1,)), [_tone(v) for _, v in days])
    total = sum(desk.days.values(), ZERO)
    return out.say(f"All saved days: {present.money(total)}", _tone(total))


def _stats(desk: Desk, rest: Sequence[str]) -> Answer:
    f = desk.figures
    if f is None:
        return Answer().say("No closed trades yet.", "dim")
    out = Answer()
    for name, value in stat_rows(f):
        out.say(f"{name.ljust(20)}{value}")
    return out


def stat_rows(f: Figures) -> list[tuple[str, str]]:
    few = f"needs {Figures.ENOUGH} trades"
    return [
        ("Closed trades", str(f.count)), ("Net", present.money(f.net)), ("Won", f"{f.wins} of {f.count}"),
        ("Expectancy", f"{present.money(f.expectancy)} a trade"),
        ("Deviation", present.money(f.deviation).lstrip("+") if f.deviation is not None else "needs 2 trades"),
        ("Payoff", present.ratio(f.payoff) if f.payoff is not None else "needs a win and a loss"),
        ("Profit factor", present.ratio(f.factor) if f.factor is not None else "needs a win and a loss"),
        ("Largest drawdown", present.money(-f.drawdown) if f.drawdown else "none"),
        ("Recovery factor", present.ratio(f.recovery) if f.recovery is not None else "no drawdown yet"),
        ("Worst 1 in 20", present.money(f.var95) if f.var95 is not None else few),
        ("Longest losing run", present.plural(f.losing_run, "trade") if f.losing_run else "none"),
        ("Fees paid", rulebook.usd(f.fees)), ("Median hold", present.hold(f.held) if f.held is not None else "not in the pictures"),
    ]


def _risk(desk: Desk, rest: Sequence[str]) -> Answer:
    if not desk.followed:
        return Answer().say("You follow no challenge now.", "dim").say("Open challenges to pick one", href="/challenges")
    out = Answer()
    for view in desk.followed:
        r = view.report
        out.say(f"{view.title}, {view.subtitle}", "head", f"/challenges/{view.row.id}")
        goal = r.needed or r.target
        out.say(f"  P&L        {present.money(r.pnl)}" + (f" of {rulebook.usd(goal)}" if goal else ""), _tone(r.pnl))
        if r.room is not None:
            low = r.room_full and r.room < r.room_full / 4
            out.say(f"  Room       {rulebook.usd(r.room)}" + (f" of {rulebook.usd(r.room_full)}" if r.room_full else ""), "warn" if low else "")
        if r.day_room is not None:
            out.say(f"  Today      {rulebook.usd(r.day_room)} may be lost")
        for check in r.asks:
            out.say(f"  Asks you   {check.name}", "warn")
    return out


def _board(desk: Desk, rest: Sequence[str]) -> Answer:
    data, ctx = desk.base["data"], desk.base["ctx"]
    detail = services.week_detail(desk.db, data, ctx.current)
    rows = [("PLAYER", "THIS WEEK", "WON")]
    ranked = sorted(detail.players, key=lambda p: (p.ret.return_pct is None, -(p.ret.return_pct or ZERO)))
    rows += [(p.player.name[:18], present.pct(p.ret.return_pct) if p.ret.return_pct is not None else "not counted" if detail.void else "waiting",
              str(data.summary.players[p.player.id].weeks_won)) for p in ranked]
    return _printed(_table(rows, right=(1, 2)), [_tone(p.ret.return_pct) for p in ranked])


def _vote(desk: Desk, rest: Sequence[str]) -> Answer:
    official, vote = desk.base["market"], desk.base["vote"]
    out = Answer().say(f"Week {desk.base['current_number']} scores {official.name if official else 'every market'}.", "head")
    if vote is None:
        return out.say("Voting is off.", "dim")
    zone = services.app_tz()
    if vote.state == "soon":
        return out.say(f"Vote for week {vote.number} opens {present.weekday_time(vote.opens, zone, desk.now)}.", "dim")
    rows = [("MARKET", "VOTES", "BY")] + [(c.market.name, str(c.count), ", ".join(p.name for p in c.players)) for c in vote.choices]
    for i, line in enumerate(_table(rows, right=(1,))):
        out.say(line, "head" if not i else "")
    if vote.state == "open":
        out.say(f"Week {vote.number}, open until {present.weekday_time(vote.closes, zone, desk.now)}. {len(vote.votes)} of {len(vote.voters)} voted.", "dim")
    return out.say("Vote" if vote.owes(desk.viewer.id) else "The market page", "warn" if vote.owes(desk.viewer.id) else "", "/market")


def _firms_by_rule(wanted: str) -> Answer:
    """'firm no time limit 50k': the search of the Firms page, in lines."""
    want = finder.wanted(wanted)
    keys = finder.matches(want)
    held = [plan for plan in finder.plans() if plan.key in keys]
    if not held:
        return Answer().say(f"No firm or rule matches {wanted[:40]}.", "warn").say("All of them", href="/challenges/firms")
    by_firm: dict[str, list[finder.Plan]] = {}
    for plan in held:
        by_firm.setdefault(plan.firm.name, []).append(plan)
    out = Answer().say(f"{present.plural(len(by_firm), 'firm')}, {present.plural(len(held), 'plan')}", "head")
    for name, found in list(by_firm.items())[:12]:
        out.say(f"{name[:26].ljust(26)}  {', '.join(p.program.name for p in found[:3])}", href=f"/challenges/firms/{found[0].firm.id}?plan={found[0].program.id}")
    if len(by_firm) > 12:
        out.say(f"{len(by_firm) - 12} more", href="/challenges/firms?" + urlencode({"q": wanted}))
    return out


def _firm(desk: Desk, rest: Sequence[str]) -> Answer:
    wanted = " ".join(rest).lower()
    if not wanted:
        return Answer().say("Say which one: firm topstep", "warn").say("All of them", href="/challenges/firms")
    squeeze: Callable[[str], str] = lambda s: "".join(c for c in s.lower() if c.isalnum())
    found = [f for f in rulebook.firms().values() if squeeze(wanted) in squeeze(f.name) or squeeze(wanted) == f.id]
    if not found:
        other = next((f for f in rulebook.listed() if squeeze(wanted) in squeeze(f.name)), None)
        if other:
            return Answer().say(f"{other.name}: no rules on file.", "warn").say(other.why, "dim")
        return _firms_by_rule(wanted)
    out = Answer()
    for firm in found[:3]:
        out.say(firm.name, "head", f"/challenges/firms/{firm.id}")
        for program in firm.programs[:8]:
            sizes = [s.size for s in program.sizes]
            span = rulebook.short_usd(min(sizes)) + (f" to {rulebook.short_usd(max(sizes))}" if len(set(sizes)) > 1 else "")
            out.say(f"  {program.name[:26].ljust(26)}  {span}")
    if len(found) > 3:
        out.say(f"{len(found) - 3} more match. Type more of the name.", "dim")
    return out


def _find(desk: Desk, rest: Sequence[str]) -> Answer:
    wanted = " ".join(rest)
    page = memory.search(desk.db, desk.player.id, memory.Search(q=wanted), private=True)
    if not page.items:
        return Answer().say(f"No picture matches {wanted[:60]}." if wanted else "No pictures yet.", "dim")
    out = Answer().say(present.plural(page.total, "picture"), "head")
    for item in page.items[:12]:
        picture = item.picture
        out.say(f"#{picture.id}  {present.day(picture.day) if picture.day else 'no day'}  {item.title}", href=f"/pictures/{picture.id}")
    return out


def _order(desk: Desk, rest: Sequence[str]) -> Answer:
    if not rest:
        return Answer().say("Say which one: order 3973322525", "warn")
    wanted = rest[0].lstrip("#")
    found = [f for f in desk.rec.fills if f.order_id == wanted] or [f for f in desk.rec.fills if f.order_id and wanted in f.order_id]
    if len(found) == 1:
        return Answer(go=f"/orders/{found[0].id}")
    if not found:
        return Answer().say(f"None of your saved orders has the ID {wanted[:40]}.", "warn")
    out = Answer().say(f"{len(found)} orders match", "head")
    for f in found[:10]:
        out.say(f"{f.order_id}  {instruments.bare(f.symbol)}  {present.short_stamp(f.closing_time)}", href=f"/orders/{f.id}")
    return out


def _clock(desk: Desk, rest: Sequence[str]) -> Answer:
    rows = [("EXCHANGE", "LOCAL", "", "")]
    rows += [(c.exchange.key, f"{c.local:%H:%M}", "OPEN" if c.open else "shut", ("closes in " if c.open else "opens in ") + c.left)
             for c in desk.clocks]
    return _printed(_table(rows), ["pos" if c.open else "dim" for c in desk.clocks]).say("Regular hours. Holidays are not in them.", "dim")


def _cal(desk: Desk, rest: Sequence[str]) -> Answer:
    coming = desk.releases(8)
    if not coming:
        return Answer().say("The calendar on file has no more dates.", "warn")
    return _printed(_table([("WHEN", "WHAT", "IN")] + [(present.short_stamp(at), name, left) for at, name, left in coming]))


def _log(desk: Desk, rest: Sequence[str]) -> Answer:
    _, count = _wanted(rest)
    zone = ZoneInfo(desk.zone)
    out = Answer()
    for e in desk.events(count):
        out.say(f"{e.at.astimezone(zone):%m-%d %H:%M}  {e.source.ljust(6)}  {e.text}", e.tone, e.href)
    return out if out.lines else out.say("Nothing yet. The log starts with your first upload.", "dim")


def _sys(desk: Desk, rest: Sequence[str]) -> Answer:
    out = Answer()
    for r in desk.system:
        out.say(f"{r.name.ljust(18)}{r.value}", {"ok": "", "warn": "warn", "bad": "neg"}[r.state])
    return out


def _feed(desk: Desk, rest: Sequence[str]) -> Answer:
    word = (rest[0].lower() if rest else "")
    if word not in ("on", "off"):
        return Answer().say("feed on or feed off", "warn")
    return Answer(set={"feed": word}).say(f"Simulated market {word}.", "dim")


_ANSWERS: dict[str, Callable[[Desk, Sequence[str]], Answer]] = {
    "help": _help, "pos": _pos, "fills": _fills, "trips": _trips, "pnl": _pnl, "stats": _stats, "risk": _risk, "board": _board, "vote": _vote,
    "firm": _firm, "find": _find, "pictures": _find, "order": _order, "clock": _clock, "cal": _cal, "log": _log, "sys": _sys, "feed": _feed,
    "go": lambda desk, rest: Answer().say("Say where: go week", "warn").say("Pages: " + ", ".join(PAGES), "dim"),
    "clear": lambda desk, rest: Answer(),
    "exit": lambda desk, rest: Answer(set={"style": ""}).say("Leaving the desk.", "dim"),
}
