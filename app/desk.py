"""The desk: what its widgets show, in every style (app/board.py says which ones a player has).

app/terminal.py answers the command line from the same figures. Nothing here is invented. The tape, positions, limits and statistics are the player's saved
orders, the clocks are the exchanges' published hours, the calendar is the official one the
challenge rules use, the execution log is what the app wrote down when it happened, and the
diagnostics are measured on the server as the page is made. The one simulation, the market
feed, runs in the browser (static/desk.js), starts from the player's own last fill, and says
SIM on its face; nothing it does reaches this module or the database.
"""
from __future__ import annotations

import statistics
import time
from dataclasses import dataclass, field
from datetime import date, datetime, time as clock_time, timedelta
from decimal import Decimal
from functools import cached_property
from typing import Any, Iterator, Optional, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from . import board, challenges, changes, extraction, instruments, memory, present, rulebook, scoring, services
from .config import get_settings
from .models import Capture, Challenge, Extraction, Player, StoredPicture, Submission, Trade, TradeChange, utcnow

ZERO = Decimal(0)
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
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


def next_changes(exchange: Exchange, now: datetime, count: int = 4) -> tuple[bool, list[datetime]]:
    """Whether an exchange is open, and its next openings and closings in turn: what a phone's
    widget needs to stay right between two readings."""
    hours = list(_sessions(exchange, now.astimezone(ZoneInfo(exchange.zone)).date()))
    ahead = sorted(moment for span in hours for moment in span if moment > now)
    return any(start <= now < end for start, end in hours), ahead[:count]


# ---------------------------------------------------------------------------
# What a desk shows
# ---------------------------------------------------------------------------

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
class Slice:
    """The closed trades of one instrument, hour or weekday."""
    name: str
    net: Decimal = ZERO
    count: int = 0
    wins: int = 0
    bar: Optional[dict] = None  # how far from the middle line (present.compare_bars)

    @property
    def rate(self) -> int:
        return round(self.wins * 100 / self.count) if self.count else 0

    def add(self, leg: Any) -> None:
        self.net += leg.net
        self.count += 1
        self.wins += leg.net > 0


@dataclass
class DayCell:
    """One day of the day map: how strong its colour is, from 1 to 3."""
    day: date
    money: Optional[Decimal]
    count: int
    tone: str = "none"  # pos | neg | busy | none
    level: int = 0
    ahead: bool = False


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
    first: str = "overview"  # the ready board of somebody who has not made their own

    @cached_property
    def items(self) -> list[board.Item]:
        """The widgets on this player's board, in order."""
        return board.load(self.db, self.player.id, self.first)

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

    @property
    def clock(self) -> str:
        return self.now.astimezone(ZoneInfo(self.zone)).strftime("%H:%M:%S")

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

    @cached_property
    def weekdays(self) -> list[tuple[int, Decimal, int]]:
        """(weekday from 0, P&L, trades): the day of the week a closed trade was opened on."""
        out: dict[int, Slice] = {}
        for leg in self.closed:
            if not leg.trip.open_unknown:
                out.setdefault(leg.opened.weekday(), Slice("")).add(leg)
        return [(day, s.net, s.count) for day, s in sorted(out.items())]

    def split(self, by: str) -> list[tuple[int, Decimal, int]]:
        return self.weekdays if by == "weekday" else self.hours

    @staticmethod
    def slot(by: str, at: int) -> str:
        return WEEKDAYS[at] if by == "weekday" else f"{at:02d}:00"

    def time_bars(self, by: str = "hour") -> list[dict]:
        """The hours or the weekdays as bars around a middle line, for a 240 by 72 drawing."""
        found = self.split(by)
        most = max((abs(v) for _, v, _ in found), default=ZERO)
        if not most:
            return []
        width = 240 / 7 if by == "weekday" else 10
        return [{"x": round(at * width + width * 0.1, 1), "w": round(width * 0.8, 1),
                 "y": round(36 - float(v / most) * 33, 1) if v > 0 else 36,
                 "h": max(1.0, round(abs(float(v / most)) * 33, 1)), "tone": "pos" if v > 0 else "neg",
                 "label": f"{self.slot(by, at)}, {present.money(v)}, {present.plural(n, 'trade')}"} for at, v, n in found]

    @cached_property
    def closed(self) -> list[Any]:
        """The closed trades, newest first."""
        return sorted((leg for leg in self.rec.book.legs if leg.closed), key=lambda leg: leg.closed, reverse=True)

    def trips(self, symbol: str = "", count: int = 12) -> list[Any]:
        return [leg for leg in self.closed if symbol in instruments.bare(leg.trip.symbol)][:count]

    def fills(self, symbol: str = "", count: int = 12) -> list[Print]:
        return [p for p in self.prints if symbol in p.symbol][:count]

    def fill_of(self, leg: Any) -> Optional[Trade]:
        """The order that closed a trade, for the link to it."""
        at = leg.trip.exit_fills[-1] if leg.trip.exit_fills else None
        fills = self.rec.fills
        return fills[at] if at is not None and at < len(fills) and fills[at].symbol == leg.trip.symbol else None

    @property
    def here(self) -> date:
        """Today, on the clock of the charts."""
        return self.now.astimezone(ZoneInfo(self.zone)).date()

    def curve(self, span: str = "all") -> Optional[dict]:
        """Closed P&L added up trade by trade: the walk of the largest drawdown, as a line."""
        week = self.base["ctx"].current
        since = {"week": week.week_start, "month": self.here - timedelta(days=30)}.get(span)
        legs = [leg for leg in reversed(self.closed) if since is None or leg.closed.date() >= since]
        if not legs:
            return None
        levels = [ZERO]
        for leg in legs:
            levels.append(levels[-1] + leg.net)
        peak, fall = ZERO, ZERO
        for level in levels:
            peak = max(peak, level)
            fall = max(fall, peak - level)
        return {"drawing": present.equity_curve(ZERO, [leg.net for leg in legs], 320, 120), "levels": levels, "net": levels[-1],
                "high": max(levels), "low": min(levels), "fall": fall, "count": len(legs), "since": legs[0].closed, "until": legs[-1].closed}

    def symbols(self, by: str = "pnl", count: int = 6) -> list[Slice]:
        out: dict[str, Slice] = {}
        for leg in self.closed:
            name = instruments.root(leg.trip.symbol) or instruments.bare(leg.trip.symbol)
            out.setdefault(name, Slice(name)).add(leg)
        order = {"trades": lambda s: (-s.count, -s.net), "rate": lambda s: (-s.rate, -s.count)}.get(by, lambda s: (-s.net, -s.count))
        found = sorted(out.values(), key=order)[:count]
        for s, bar in zip(found, present.compare_bars([s.net for s in found], 50)):
            s.bar = bar
        return found

    def day_map(self, weeks: int = 8, show: str = "pnl") -> list[list[DayCell]]:
        """The last weeks as columns of days, each as strong as it was large against the others."""
        counts: dict[date, int] = {}
        for leg in self.closed:
            counts[leg.closed.date()] = counts.get(leg.closed.date(), 0) + 1
        monday = self.here - timedelta(days=self.here.weekday())
        first = monday - timedelta(weeks=weeks - 1)
        weekend = any(d >= first and d.weekday() > 4 for d in counts)
        inside = [d for d in counts if d >= first]
        most = max((Decimal(counts[d]) if show == "trades" else abs(self.days[d]) for d in inside), default=ZERO)
        out = []
        for n in range(weeks):
            column = []
            for step in range(7 if weekend else 5):
                day = first + timedelta(weeks=n, days=step)
                cell = DayCell(day, self.days.get(day), counts.get(day, 0), ahead=day > self.here)
                if cell.count and most:
                    size = Decimal(cell.count) if show == "trades" else abs(cell.money)
                    cell.level = min(3, 1 + int(size * 3 / most)) if size else 1
                    cell.tone = "busy" if show == "trades" or not cell.money else "pos" if cell.money > 0 else "neg"
                column.append(cell)
            out.append(column)
        return out

    # ---- The battle -----------------------------------------------------------------------------

    @cached_property
    def week(self) -> services.WeekDetail:
        return services.week_detail(self.db, self.base["data"], self.base["ctx"].current)

    @property
    def table(self) -> list[services.PlayerWeek]:
        """This week's players, the best return first and those without one last."""
        return sorted(self.week.players, key=lambda p: (p.ret.return_pct is None, -(p.ret.return_pct or ZERO)))

    @property
    def mine(self) -> Optional[Decimal]:
        """The player's own return this week, as it is scored."""
        return next((p.ret.return_pct for p in self.week.players if p.player.id == self.player.id), None)

    @cached_property
    def week_days(self) -> list[services.DayStatus]:
        ctx = self.base["ctx"]
        submission = self.db.scalar(select(Submission).where(Submission.player_id == self.player.id, Submission.week_id == ctx.current.id))
        return services.player_days(self.db, self.player, ctx.current, submission, open_for_late=True)

    def pictures(self, count: int = 6) -> list[Any]:
        return memory.search(self.db, self.player.id, memory.Search(), private=True, first=self.base["ctx"].rules.first).items[:count]

    def offers(self, show: str = "best", count: int = 5) -> list[challenges.Offer]:
        """Plans the player's own trades suit, or would break: what /challenges/fit lists."""
        found = challenges.fits(self.player)
        if show == "worst":
            return [o for o in reversed(found) if o.data["level"] == "poor"][:count]
        return [o for o in found if o.data["level"] != "poor"][:count]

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

    SOURCES = {"reading": ("INGEST", "READER"), "book": ("BOOK", "EDIT")}

    def events(self, limit: int = 40, only: str = "all") -> list[Event]:
        """The app's own record of this player's data, newest first."""
        if only in self.SOURCES:
            return [e for e in self._events(limit) if e.source in self.SOURCES[only]][:limit]
        return self._events(limit)

    def _events(self, limit: int) -> list[Event]:
        db, me = self.db, self.player.id
        out: list[Event] = []
        numbers = {w.id: self.base["ctx"].number(w) for w in self.base["ctx"].weeks}
        captures = db.execute(
            select(Capture, StoredPicture).join(Submission, Capture.submission_id == Submission.id)
            .outerjoin(StoredPicture, Capture.picture_id == StoredPicture.id)
            .where(Submission.player_id == me, Submission.week_id.in_(numbers), Capture.frame_index.is_(None)).order_by(Capture.uploaded_at.desc()).limit(limit))
        for capture, picture in captures:
            name = (picture.filename if picture else "") or f"picture {capture.id}"
            out.append(Event(capture.uploaded_at, "INGEST", f"{name} received, {capture.sha256[:8]}",
                             href=f"/pictures/{picture.id}" if picture else ""))
        passes = db.execute(
            select(Extraction.created_at, Extraction.pass_no, Extraction.model, Extraction.raw_json, Capture.picture_id)
            .join(Capture, Extraction.capture_id == Capture.id).join(Submission, Capture.submission_id == Submission.id)
            .where(Submission.player_id == me, Submission.week_id.in_(numbers)).order_by(Extraction.created_at.desc()).limit(limit))
        for at, pass_no, model, raw, picture_id in passes:
            failed = isinstance(raw, dict) and raw.get("_failed")
            rows = sum(len(v) for k, v in raw.items() if k.endswith("rows") and isinstance(v, list)) if isinstance(raw, dict) else 0
            screen = memory.SCREENS.get(raw.get("screen_type", ""), "picture") if isinstance(raw, dict) else "picture"
            found = "no answer" if failed else f"{screen.lower()}, {present.plural(rows, 'row')}" if rows else screen.lower()
            out.append(Event(at, "READER", f"pass {pass_no} {model}: {found}", "neg" if failed else "",
                             f"/pictures/{picture_id}" if picture_id else ""))
        for line in db.scalars(select(TradeChange).where(TradeChange.player_id == me, TradeChange.week_id.in_(numbers))
                               .order_by(TradeChange.created_at.desc()).limit(limit)):
            kind = changes.KINDS.get(line.kind, line.kind)
            out.append(Event(line.created_at, "EDIT", f"{kind}: {line.label}" if line.label else kind,
                             "warn" if line.undone_at is None else "", "/changes"))
        for sub in db.scalars(select(Submission).where(Submission.player_id == me, Submission.week_id.in_(numbers), Submission.confirmed_at.is_not(None))
                              .order_by(Submission.confirmed_at.desc()).limit(limit)):
            count = db.scalar(select(func.count(Trade.id)).where(Trade.submission_id == sub.id))
            out.append(Event(sub.confirmed_at, "BOOK", f"week {numbers.get(sub.week_id, '')} saved, {present.plural(count, 'order')}, "
                             + ("reconciled" if sub.reconciled else "equity not explained"), "pos" if sub.reconciled else "warn",
                             f"/week/{sub.week.week_start}"))
        for row in db.scalars(select(Challenge).where(Challenge.player_id == me).order_by(Challenge.id.desc()).limit(limit)):
            if challenges.over_before(row, self.rec.since):
                continue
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
            Reading("Your archive", f"{present.plural(memory.search(self.db, self.player.id, memory.Search(), private=True, first=self.base['ctx'].rules.first).all, 'picture')}, "
                                    f"{present.plural(len(self.rec.fills), 'order')}"),
        ]
        return out

    @property
    def healthy(self) -> bool:
        return all(r.state != "bad" for r in self.system)
