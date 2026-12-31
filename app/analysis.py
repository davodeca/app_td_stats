"""Trade breakdown: fills grouped into round trips, then risk and habit figures.

Pure Python: no database, no HTTP, no model. Every number on the breakdown page
and every number the model is shown comes from here. The model only describes
these figures; it never computes one.

A *trip* is one position from flat to flat in one symbol: the fills that open
it, add to it, trim it and finally close it. A fill that closes a position and
keeps going (a flip) ends one trip and opens the next.

Planned risk needs a stop level, and a capture only sometimes shows one: as a
Stop Loss on the order that opened the trip, or as a stop order (usually one
that was cancelled when the position closed another way). When neither appears,
the trip's risk is unknown, which is not the same as "no stop was used".
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Callable, Optional, Sequence

from . import present, scoring
from .instruments import bare, point_value, same_instrument

ZERO = Decimal(0)
HUNDRED = Decimal(100)

# Below this many closed trips a ratio is shown with a "small sample" note;
# below MIN_TRIPS it is not shown at all.
SMALL_SAMPLE = 10
MIN_TRIPS = 3

AFTER_LOSS_WINDOW = timedelta(minutes=60)  # a trip opened this soon after a losing one closed
BIGGER_FACTOR = Decimal("1.5")  # ... with at least this much more size than the losing trip
QUICK_TRIP = timedelta(minutes=5)
LARGE_LOSS_PCT = Decimal(2)  # of the account, one trip (also used for planned risk)
SEVERE_LOSS_PCT = Decimal(5)
# A bracket's other leg is cancelled the moment one leg fills; allow for the clock.
LEG_CANCEL_SLACK = timedelta(minutes=2)
PAST_STOP_R = Decimal("-1.1")  # lost more than 1.1 times the planned risk

TAG_LABELS = {
    "carried": "opened in an earlier week",
    "after_loss": "opened within an hour of a losing trip",
    "bigger_after_loss": "bigger size straight after a loss",
    "quick": "under 5 minutes",
    "stop_exit": "closed by a stop order",
    "scaled_in": "added to",
    "scaled_out": "closed in parts",
    "biggest_win": "biggest win",
    "biggest_loss": "biggest loss",
    "large_loss": "lost 2% or more of the account",
    "oversized": "twice the usual size or more",
    "no_stop": "no stop seen",
    "past_stop": "lost more than planned",
    "big_risk": "risked 2% or more",
}
STOP_SOURCES = {
    "stop_loss": "stop loss on the opening order",
    "stop_order": "stop order",
}


# ---------------------------------------------------------------------------
# Round trips
# ---------------------------------------------------------------------------

@dataclass
class Trip:
    symbol: str
    direction: int  # +1 long, -1 short
    opened_at: datetime
    closed_at: Optional[datetime] = None  # None: still open
    fills: list[int] = field(default_factory=list)  # positions in the fills sequence
    entry_fills: list[int] = field(default_factory=list)  # the fills that opened or added
    exit_fills: list[int] = field(default_factory=list)  # the fills that trimmed or closed
    entries: int = 0
    exits: int = 0
    size: Decimal = ZERO  # quantity open right now
    peak: Decimal = ZERO  # largest quantity open at any moment
    entry_qty: Decimal = ZERO
    entry_cost: Decimal = ZERO
    exit_qty: Decimal = ZERO
    exit_value: Decimal = ZERO
    realised: Decimal = ZERO  # P&L of the closing fills (commission on those fills included)
    opening_commission: Decimal = ZERO
    commission: Decimal = ZERO
    exit_type: Optional[str] = None  # order type of the last closing fill
    # Filled in by analyse(), which knows the account and the other trips:
    number: int = 0  # 1-based, in closing order within the breakdown
    size_pct: Optional[Decimal] = None  # peak qty x average entry, as % of the account
    account_pct: Optional[Decimal] = None  # net P&L as % of the account
    tags: list[str] = field(default_factory=list)
    # Planned levels, when a capture shows them (see attach_levels):
    open_unknown: bool = False  # no picture shows when it was opened, so how long it was held is not known
    stop: Optional[Decimal] = None  # the first stop on the losing side of the entry
    stop_source: Optional[str] = None  # a key of STOP_SOURCES
    target: Optional[Decimal] = None  # the first take-profit on the winning side
    risk: Optional[Decimal] = None  # |average entry - stop| x peak quantity
    risk_pct: Optional[Decimal] = None  # risk as % of the account
    r_multiple: Optional[Decimal] = None  # net / risk
    planned_rr: Optional[Decimal] = None  # |target - entry| / |entry - stop|

    @property
    def side(self) -> str:
        return "long" if self.direction > 0 else "short"

    @property
    def entry_price(self) -> Optional[Decimal]:
        return self.entry_cost / self.entry_qty if self.entry_qty else None

    @property
    def exit_price(self) -> Optional[Decimal]:
        return self.exit_value / self.exit_qty if self.exit_qty else None

    @property
    def net(self) -> Decimal:
        """Realised P&L less the commission paid to open."""
        return self.realised - self.opening_commission

    @property
    def held(self) -> Optional[timedelta]:
        return None if self.closed_at is None or self.open_unknown else self.closed_at - self.opened_at

    @property
    def move_pct(self) -> Optional[Decimal]:
        """How far price moved in the trip's favour, entry to exit, in percent."""
        entry, exit_ = self.entry_price, self.exit_price
        if not entry or exit_ is None:
            return None
        return (exit_ - entry) / entry * HUNDRED * self.direction

    @property
    def outcome(self) -> str:
        return "win" if self.net > 0 else "loss" if self.net < 0 else "flat"

    @property
    def tag_labels(self) -> list[str]:
        return [TAG_LABELS[t] for t in self.tags if t in TAG_LABELS]

    @property
    def stop_label(self) -> Optional[str]:
        return STOP_SOURCES.get(self.stop_source or "")


def build_trips(fills: Sequence[Any]) -> tuple[list[Trip], list[Trip]]:
    """Group fills into trips. Returns (closed trips in closing order, trips still open).

    Fills are taken in time order, as the FIFO scorer takes them, so a trip's
    realised P&L is the same per-fill P&L the week page shows.
    """
    closures = scoring.pair_fifo(fills)
    order = sorted(range(len(fills)), key=lambda i: (fills[i].closing_time, i))
    open_trips: dict[str, Trip] = {}
    closed: list[Trip] = []
    for index in order:
        fill = fills[index]
        sign = 1 if fill.side == "buy" else -1
        qty, price = Decimal(fill.qty), Decimal(fill.fill_price)
        commission = Decimal(fill.commission or 0)
        key = bare(fill.symbol)
        trip = open_trips.get(key)
        if trip is not None and trip.direction != sign:
            take = min(qty, trip.size)
            trip.fills.append(index)
            trip.exit_fills.append(index)
            trip.exits += 1
            trip.exit_qty += take
            trip.exit_value += take * price
            trip.size -= take
            trip.commission += commission
            trip.realised += scoring.realised_pnl(fill, closures.get(index)) or ZERO
            trip.exit_type = fill.order_type if getattr(fill, "order_type", None) else trip.exit_type
            qty -= take
            commission = ZERO  # a flip's commission is already in the closing P&L
            if trip.size == 0:
                trip.closed_at = fill.closing_time
                closed.append(trip)
                del open_trips[key]
            trip = None
        if qty > 0 and not scoring.marked(fill, scoring.OPENED_EARLIER):
            if trip is None:
                trip = Trip(fill.symbol, sign, fill.closing_time)
                open_trips[key] = trip
            trip.open_unknown = trip.open_unknown or scoring.marked(fill, scoring.TIME_UNKNOWN)
            trip.fills.append(index)
            trip.entry_fills.append(index)
            trip.entries += 1
            trip.entry_qty += qty
            trip.entry_cost += qty * price
            trip.size += qty
            trip.peak = max(trip.peak, trip.size)
            trip.commission += commission
            trip.opening_commission += commission
    still_open = sorted(open_trips.values(), key=lambda t: (t.opened_at, t.symbol))
    return closed, still_open


# ---------------------------------------------------------------------------
# Planned stop and target
# ---------------------------------------------------------------------------

def _kind(order: Any) -> str:
    return (getattr(order, "order_type", None) or "").lower()


def _level(order: Any, name: str) -> Optional[Decimal]:
    value = getattr(order, name, None)
    return None if value is None else Decimal(value)


def _started(order: Any) -> datetime:
    return getattr(order, "placing_time", None) or order.closing_time


def _guards(trip: Trip, order: Any) -> bool:
    """Was this unfilled order an exit waiting on this trip's position?

    Same symbol, the side that would close the position, and alive while the
    position was open. Without a placing time, the order must have been
    cancelled while the trip was open or just as it closed (a bracket's other leg).
    """
    if not same_instrument(order.symbol, trip.symbol) or order.side != ("sell" if trip.direction > 0 else "buy"):
        return False
    placed, closed = getattr(order, "placing_time", None), getattr(order, "closing_time", None)
    if placed is not None:
        return placed <= trip.closed_at and (closed is None or closed >= trip.opened_at)
    return closed is not None and trip.opened_at <= closed <= trip.closed_at + LEG_CANCEL_SLACK


def attach_levels(trip: Trip, fills: Sequence[Any], orders: Sequence[Any]) -> None:
    """Find the trip's first stop and first target in what the captures show, then its risk.

    A stop counts only on the losing side of the average entry (below it for a
    long), so a stop already moved past the entry is not mistaken for the risk
    taken. A Stop Loss printed on an opening order wins over separate stop orders.
    """
    entry = trip.entry_price
    if entry is None or trip.closed_at is None or not trip.peak:
        return
    losing = (lambda level: level < entry) if trip.direction > 0 else (lambda level: level > entry)
    winning = (lambda level: level > entry) if trip.direction > 0 else (lambda level: level < entry)

    printed = [
        (fills[i].closing_time, _level(fills[i], "stop_loss")) for i in trip.entry_fills
        if _level(fills[i], "stop_loss") is not None
    ]
    stops = [(when, level, "stop_loss") for when, level in printed if losing(level)]
    if not stops:
        exits = [fills[i] for i in trip.exit_fills]
        waiting = [o for o in orders if _guards(trip, o)]
        stops = [
            (_started(o), _level(o, "stop_price"), "stop_order") for o in exits + waiting
            if "stop" in _kind(o) and _level(o, "stop_price") is not None and losing(_level(o, "stop_price"))
        ]
    if stops:
        _, trip.stop, trip.stop_source = min(stops, key=lambda s: s[0])

    targets = [
        (fills[i].closing_time, _level(fills[i], "take_profit")) for i in trip.entry_fills
        if _level(fills[i], "take_profit") is not None and winning(_level(fills[i], "take_profit"))
    ]
    if not targets:
        targets = [
            (_started(o), _level(o, "limit_price")) for o in orders
            if _guards(trip, o) and "limit" in _kind(o) and "stop" not in _kind(o)
            and _level(o, "limit_price") is not None and winning(_level(o, "limit_price"))
        ]
    if targets:
        trip.target = min(targets, key=lambda t: t[0])[1]

    if trip.stop is None:
        return
    per_unit = abs(entry - trip.stop)
    trip.risk = per_unit * trip.peak * point_value(trip.symbol)
    trip.r_multiple = trip.net / trip.risk
    if trip.target is not None:
        trip.planned_rr = abs(trip.target - entry) / per_unit


# ---------------------------------------------------------------------------
# The breakdown
# ---------------------------------------------------------------------------

@dataclass
class Flag:
    level: str  # good | info | warn | bad
    code: str
    text: str


@dataclass
class SideSummary:
    trips: int = 0
    wins: int = 0
    net: Decimal = ZERO

    @property
    def win_rate(self) -> Optional[Decimal]:
        return Decimal(self.wins) / self.trips * HUNDRED if self.trips else None


@dataclass
class SymbolRow:
    symbol: str
    trips: int
    wins: int
    net: Decimal
    share: Decimal  # of all closed trips, percent


@dataclass
class DayRow:
    day: date
    trips: int
    net: Decimal


@dataclass
class Breakdown:
    start: date
    end: date
    equity_base: Decimal  # account value the percentages are measured against
    trips: list[Trip] = field(default_factory=list)  # closed inside the window, in closing order
    open_trips: list[Trip] = field(default_factory=list)  # still open at the end of the window
    aside: list[Trip] = field(default_factory=list)  # closed in the window, outside the week's market: not scored
    fill_count: int = 0  # fills inside the window
    wins: int = 0
    losses: int = 0
    flats: int = 0
    net: Decimal = ZERO
    gross_profit: Decimal = ZERO
    gross_loss: Decimal = ZERO  # negative or zero
    win_rate: Optional[Decimal] = None
    profit_factor: Optional[Decimal] = None  # None when there was no losing trip
    expectancy: Optional[Decimal] = None  # average net per trip
    avg_win: Optional[Decimal] = None
    avg_loss: Optional[Decimal] = None
    payoff: Optional[Decimal] = None  # average win / |average loss|
    best: Optional[Trip] = None
    worst: Optional[Trip] = None
    max_drawdown: Decimal = ZERO  # deepest fall from a peak of closed-trip results
    max_drawdown_pct: Optional[Decimal] = None
    win_streak: int = 0
    loss_streak: int = 0
    hold_median: Optional[timedelta] = None
    hold_win: Optional[timedelta] = None  # median, winning trips
    hold_loss: Optional[timedelta] = None  # median, losing trips
    size_median_pct: Optional[Decimal] = None
    size_max_pct: Optional[Decimal] = None
    commission: Decimal = ZERO  # on fills inside the window
    commission_share: Optional[Decimal] = None  # of gross profit, percent
    long: SideSummary = field(default_factory=SideSummary)
    short: SideSummary = field(default_factory=SideSummary)
    by_symbol: list[SymbolRow] = field(default_factory=list)
    by_day: list[DayRow] = field(default_factory=list)
    style: str = ""
    flags: list[Flag] = field(default_factory=list)
    reconciled: Optional[bool] = None
    # Planned risk, over the closed trips whose stop the captures show:
    with_stop: int = 0
    risk_avg_pct: Optional[Decimal] = None
    riskiest: Optional[Trip] = None  # the largest planned risk against the account
    r_avg: Optional[Decimal] = None  # only from MIN_TRIPS trips with a stop
    with_target: int = 0  # trips with both a stop and a target
    planned_rr_avg: Optional[Decimal] = None

    @property
    def count(self) -> int:
        return len(self.trips)

    @property
    def has_stops(self) -> bool:
        return self.with_stop > 0

    @property
    def without_stop(self) -> int:
        return self.count - self.with_stop

    @property
    def enough(self) -> bool:
        """Enough closed trips for a ratio to be shown at all."""
        return self.count >= MIN_TRIPS

    @property
    def small(self) -> bool:
        """Ratios are shown, with a note that they say little yet."""
        return self.count < SMALL_SAMPLE

    def trip(self, number: int) -> Optional[Trip]:
        return next((t for t in self.trips if t.number == number), None)


def _pct(part: Decimal, whole: Decimal) -> Optional[Decimal]:
    return part / whole * HUNDRED if whole else None


def _median(values: list) -> Any:
    return statistics.median(values) if values else None


describe_hold = present.hold  # '45 s', '12 min', '3.5 h', '2.1 days': rounded for reading only


def _style(b: Breakdown) -> str:
    if not b.trips:
        return ""
    hold = b.hold_median
    if hold is None:
        pace = "How long trips last is not in the pictures"
    elif hold < timedelta(minutes=15):
        pace = "Scalping: most trips last minutes"
    elif hold < timedelta(days=1):
        pace = "Day trading: most trips close within the day"
    else:
        pace = "Swing trading: most trips are held for days"
    longs = b.long.trips
    share = Decimal(longs) / b.count * HUNDRED
    if share >= 80:
        bias = "almost all long"
    elif share <= 20:
        bias = "almost all short"
    elif share >= 60:
        bias = "mostly long"
    elif share <= 40:
        bias = "mostly short"
    else:
        bias = "long and short alike"
    symbols = len(b.by_symbol)
    where = f"{symbols} symbol" if symbols == 1 else f"{symbols} symbols"
    return f"{pace}; {bias}; {where}."


def analyse(
    fills: Sequence[Any],
    start: date,
    end: date,
    equity_base: Decimal,
    reconciled: Optional[bool] = None,
    orders: Sequence[Any] = (),
    counts: Optional[Callable[[str, date], bool]] = None,
) -> Breakdown:
    """The breakdown of trips that closed between `start` and `end`, inclusive.

    `fills` should hold the player's fills up to `end`, earlier ones included, so
    a position opened before `start` is matched to its real entry. `orders` are
    the unfilled orders over the same weeks; cancelled stops and targets among
    them give the trips their planned levels. `counts` says whether a trade in this
    symbol counted on this day (app/voting.py); trips that did not are kept in `aside`.
    """
    upto = [f for f in fills if f.closing_time.date() <= end]
    closed, still_open = build_trips(upto)
    b = Breakdown(start=start, end=end, equity_base=Decimal(equity_base), reconciled=reconciled)
    b.trips = [t for t in closed if start <= t.closed_at.date() <= end]
    b.open_trips = still_open
    in_window = [f for f in upto if f.closing_time.date() >= start]
    if counts is not None:
        b.aside = [t for t in b.trips if not counts(t.symbol, t.closed_at.date())]
        b.trips = [t for t in b.trips if counts(t.symbol, t.closed_at.date())]
        b.open_trips = [t for t in still_open if counts(t.symbol, end)]
        in_window = [f for f in in_window if counts(f.symbol, f.closing_time.date())]
    b.fill_count = len(in_window)
    b.commission = sum((Decimal(f.commission or 0) for f in in_window), ZERO)

    for number, trip in enumerate(b.trips, 1):
        trip.number = number
        if trip.opened_at.date() < start:
            trip.tags.append("carried")
    for trip in b.trips + b.open_trips:
        entry = trip.entry_price
        if entry is not None and b.equity_base:
            trip.size_pct = _pct(trip.peak * entry * point_value(trip.symbol), b.equity_base)
        if trip.closed_at is not None and b.equity_base:
            trip.account_pct = _pct(trip.net, b.equity_base)
    for trip in b.trips:
        attach_levels(trip, upto, orders)
        if trip.risk is not None and b.equity_base:
            trip.risk_pct = _pct(trip.risk, b.equity_base)

    if not b.trips:
        b.flags = _flags(b)
        return b

    nets = [t.net for t in b.trips]
    wins = [n for n in nets if n > 0]
    losses = [n for n in nets if n < 0]
    b.wins, b.losses = len(wins), len(losses)
    b.flats = len(nets) - b.wins - b.losses
    b.net = sum(nets, ZERO)
    b.gross_profit = sum(wins, ZERO)
    b.gross_loss = sum(losses, ZERO)
    b.win_rate = Decimal(b.wins) / b.count * HUNDRED
    b.expectancy = b.net / b.count
    if wins:
        b.avg_win = b.gross_profit / len(wins)
    if losses:
        b.avg_loss = b.gross_loss / len(losses)
        b.profit_factor = b.gross_profit / -b.gross_loss
    if b.avg_win is not None and b.avg_loss:
        b.payoff = b.avg_win / -b.avg_loss
    b.best = max(b.trips, key=lambda t: (t.net, -t.number)) if wins else None
    b.worst = min(b.trips, key=lambda t: (t.net, t.number)) if losses else None
    if b.best:
        b.best.tags.append("biggest_win")
    if b.worst:
        b.worst.tags.append("biggest_loss")

    # Closed-trip equity curve: how far results fell from their best point.
    level = peak = b.equity_base
    for net in nets:
        level += net
        peak = max(peak, level)
        if peak - level > b.max_drawdown:
            b.max_drawdown = peak - level
            b.max_drawdown_pct = _pct(peak - level, peak)

    run_kind, run = None, 0
    for trip in b.trips:
        kind = trip.outcome
        run = run + 1 if kind == run_kind else 1
        run_kind = kind
        if kind == "win":
            b.win_streak = max(b.win_streak, run)
        elif kind == "loss":
            b.loss_streak = max(b.loss_streak, run)

    timed = [t for t in b.trips if t.held is not None]
    b.hold_median = _median([t.held for t in timed])
    b.hold_win = _median([t.held for t in timed if t.net > 0])
    b.hold_loss = _median([t.held for t in timed if t.net < 0])
    sizes = [t.size_pct for t in b.trips if t.size_pct is not None]
    b.size_median_pct = _median(sizes)
    b.size_max_pct = max(sizes) if sizes else None
    if b.gross_profit:
        b.commission_share = _pct(b.commission, b.gross_profit)

    for trip in b.trips:
        side = b.long if trip.direction > 0 else b.short
        side.trips += 1
        side.wins += trip.net > 0
        side.net += trip.net

    per_symbol: dict[str, list[Trip]] = defaultdict(list)
    for trip in b.trips:
        per_symbol[trip.symbol].append(trip)
    b.by_symbol = sorted(
        (
            SymbolRow(symbol, len(ts), sum(t.net > 0 for t in ts), sum((t.net for t in ts), ZERO),
                      Decimal(len(ts)) / b.count * HUNDRED)
            for symbol, ts in per_symbol.items()
        ),
        key=lambda row: (-row.trips, -abs(row.net), row.symbol),
    )
    per_day: dict[date, list[Trip]] = defaultdict(list)
    for trip in b.trips:
        per_day[trip.closed_at.date()].append(trip)
    b.by_day = [DayRow(d, len(ts), sum((t.net for t in ts), ZERO)) for d, ts in sorted(per_day.items())]

    stopped = [t for t in b.trips if t.risk is not None]
    b.with_stop = len(stopped)
    risks = [t.risk_pct for t in stopped if t.risk_pct is not None]
    if risks:
        b.risk_avg_pct = sum(risks, ZERO) / len(risks)
        b.riskiest = max(stopped, key=lambda t: (t.risk_pct or ZERO, -t.number))
    if len(stopped) >= MIN_TRIPS:
        b.r_avg = sum((t.r_multiple for t in stopped), ZERO) / len(stopped)
    planned = [t.planned_rr for t in stopped if t.planned_rr is not None]
    b.with_target = len(planned)
    if planned:
        b.planned_rr_avg = sum(planned, ZERO) / len(planned)

    _tag(b)
    b.style = _style(b)
    b.flags = _flags(b)
    return b


def _tag(b: Breakdown) -> None:
    """Per-trip tags that need the other trips for context."""
    usual = b.size_median_pct
    closed_order = sorted(b.trips, key=lambda t: (t.closed_at, t.number))
    for trip in b.trips:
        # The trip that closed most recently before this one opened, any symbol.
        last = next((o for o in reversed(closed_order) if o.closed_at <= trip.opened_at and o is not trip), None)
        if last is not None and last.net < 0 and not trip.open_unknown and trip.opened_at - last.closed_at <= AFTER_LOSS_WINDOW:
            trip.tags.append("after_loss")
            if (
                trip.size_pct is not None and last.size_pct
                and trip.size_pct >= last.size_pct * BIGGER_FACTOR
            ):
                trip.tags.append("bigger_after_loss")
        held = trip.held
        if held is not None and held < QUICK_TRIP:
            trip.tags.append("quick")
        if trip.exit_type and "stop" in trip.exit_type.lower():
            trip.tags.append("stop_exit")
        if trip.entries > 1:
            trip.tags.append("scaled_in")
        if trip.exits > 1:
            trip.tags.append("scaled_out")
        if trip.account_pct is not None and trip.account_pct <= -LARGE_LOSS_PCT:
            trip.tags.append("large_loss")
        if (
            usual and b.count >= 4 and trip.size_pct is not None
            and trip.size_pct >= usual * 2
        ):
            trip.tags.append("oversized")
        if b.has_stops and trip.stop is None:
            trip.tags.append("no_stop")  # only worth saying when other trips show one
        if trip.r_multiple is not None and trip.r_multiple < PAST_STOP_R:
            trip.tags.append("past_stop")
        if trip.risk_pct is not None and trip.risk_pct >= LARGE_LOSS_PCT:
            trip.tags.append("big_risk")


def _money(value: Decimal) -> str:
    sign = "−" if value < 0 else "+" if value > 0 else ""
    return f"{sign}{abs(value):,.2f}"


def _r_text(value: Decimal) -> str:
    """+1.53R / −3.00R, signed the way the page signs money."""
    sign = "−" if value < 0 else "+" if value > 0 else ""
    return f"{sign}{abs(value):.2f}R"


def _p(value: Optional[Decimal], places: int = 1) -> str:
    return "—" if value is None else f"{value:.{places}f}"


def _flags(b: Breakdown) -> list[Flag]:
    """Plain statements about what the numbers show, most important first."""
    flags: list[Flag] = []
    if b.reconciled is False:
        flags.append(Flag("warn", "unreconciled",
                          "This week did not reconcile with the equity change, so a trade may be missing "
                          "or misread. Treat these figures as incomplete."))
    if not b.trips:
        if b.open_trips:
            flags.append(Flag("info", "only_open",
                              "No position was closed yet; the open ones are listed below."))
        return flags
    if b.count < MIN_TRIPS:
        flags.append(Flag("info", "not_enough",
                          f"Not enough data: {b.count} closed trip{'s' if b.count != 1 else ''}. "
                          "Ratios need at least 3 and say little before 10."))
    elif b.small:
        flags.append(Flag("info", "small_sample",
                          f"Small sample: {b.count} closed trips. One more trip can move the ratios a lot."))

    worst = b.worst
    if worst is not None and worst.account_pct is not None:
        loss = -worst.account_pct
        where = f"{worst.symbol}, trip {worst.number}"
        if loss >= SEVERE_LOSS_PCT:
            flags.append(Flag("bad", "severe_loss",
                              f"One trip lost {_p(loss, 2)}% of the account ({where})."))
        elif loss >= LARGE_LOSS_PCT:
            flags.append(Flag("warn", "large_loss",
                              f"One trip lost {_p(loss, 2)}% of the account ({where}). Many traders cap a "
                              "single loss at 1–2%."))
        elif b.count >= MIN_TRIPS:
            flags.append(Flag("good", "losses_small",
                              f"No trip lost more than {_p(loss, 2)}% of the account."))
        if b.avg_win and b.count >= MIN_TRIPS and -worst.net > b.gross_profit and b.wins:
            flags.append(Flag("warn", "loss_ate_wins",
                              f"The biggest loss ({_money(worst.net)}) was larger than all "
                              f"{b.wins} winning trip{'s' if b.wins != 1 else ''} together ({_money(b.gross_profit)})."))

    flags.extend(_risk_flags(b))

    if b.enough and b.expectancy is not None:
        if b.expectancy < 0 and b.payoff is not None and b.payoff < 1 and b.win_rate is not None and b.win_rate < 50:
            flags.append(Flag("bad", "negative_edge",
                              f"Average loss was bigger than average win (payoff {_p(b.payoff, 2)}) and fewer "
                              f"than half the trips won ({_p(b.win_rate)}%). That combination loses money "
                              "whichever way the market goes."))
        elif b.profit_factor is not None and b.profit_factor >= Decimal("1.5") and not b.small:
            flags.append(Flag("good", "edge",
                              f"Profit factor {_p(b.profit_factor, 2)} over {b.count} trips: winners "
                              "outweighed losers by a clear margin."))

    if b.hold_win and b.hold_loss and b.wins >= 3 and b.losses >= 3:
        if b.hold_loss >= b.hold_win * 1.5:
            ratio = b.hold_loss / b.hold_win
            flags.append(Flag("warn", "held_losers",
                              f"Losing trips were held {ratio:.1f}× longer than winning ones "
                              f"({describe_hold(b.hold_loss)} against {describe_hold(b.hold_win)}, medians)."))
        elif b.hold_win >= b.hold_loss * 1.5:
            flags.append(Flag("good", "held_winners",
                              f"Winning trips were held longer than losing ones "
                              f"({describe_hold(b.hold_win)} against {describe_hold(b.hold_loss)}, medians)."))

    bigger = [t for t in b.trips if "bigger_after_loss" in t.tags]
    after = [t for t in b.trips if "after_loss" in t.tags]
    if bigger:
        numbers = ", ".join(str(t.number) for t in bigger[:6])
        flags.append(Flag("warn", "size_after_loss",
                          f"Size went up straight after a loss {len(bigger)} time{'s' if len(bigger) != 1 else ''} "
                          f"(trip {numbers}). After-loss trips: {sum(t.net > 0 for t in after)} of {len(after)} won."))

    if b.loss_streak >= 4:
        flags.append(Flag("warn", "loss_streak", f"{b.loss_streak} losing trips in a row at one point."))

    if b.commission_share is not None and b.commission_share >= 25:
        flags.append(Flag("warn", "commission",
                          f"Commission took {_p(b.commission_share)}% of the gross profit "
                          f"({_money(-b.commission)} on {b.fill_count} fills)."))

    if b.size_max_pct is not None and b.size_max_pct > 100:
        flags.append(Flag("info", "leverage",
                          f"At its largest a position was worth {_p(b.size_max_pct, 0)}% of the account "
                          "(price × quantity), so leverage was in use."))

    if b.by_symbol and b.count >= 5 and b.by_symbol[0].share >= 60 and len(b.by_symbol) > 1:
        top = b.by_symbol[0]
        flags.append(Flag("info", "concentration",
                          f"{_p(top.share, 0)}% of trips were in {top.symbol} ({_money(top.net)} there)."))

    if b.losses >= 3 and all(t.exit_type for t in b.trips if t.net < 0):
        stopped = sum("stop_exit" in t.tags for t in b.trips if t.net < 0)
        if stopped == 0:
            flags.append(Flag("info", "no_stops",
                              f"None of the {b.losses} losing trips was closed by a stop order; "
                              "each was closed by hand or by a limit."))
        elif stopped == b.losses:
            flags.append(Flag("good", "stops",
                              f"All {b.losses} losing trips were closed by a stop order."))

    if len(b.by_day) >= 2:
        busiest = max(b.by_day, key=lambda d: (d.trips, -d.net))
        others = [d.trips for d in b.by_day if d is not busiest]
        if busiest.trips >= 6 and busiest.trips >= 2 * statistics.median(others):
            flags.append(Flag("info", "busy_day",
                              f"{busiest.day:%a %b} {busiest.day.day} was the busiest day: {busiest.trips} trips, "
                              f"{_money(busiest.net)}."))

    if b.open_trips:
        names = ", ".join(sorted({t.symbol for t in b.open_trips}))
        flags.append(Flag("info", "open",
                          f"Still open at the end: {names}. End equity includes their unrealised result; "
                          "the trip figures do not."))

    order = {"bad": 0, "warn": 1, "info": 2, "good": 3}
    return sorted(flags, key=lambda f: order[f.level])


def _numbers(trips: list[Trip]) -> str:
    shown = ", ".join(str(t.number) for t in trips[:6])
    return f"trip {shown}" + (" and more" if len(trips) > 6 else "")


def _risk_flags(b: Breakdown) -> list[Flag]:
    """What the stops in the captures say about the risk taken before each trip."""
    if not b.has_stops:
        return [Flag("info", "risk_unknown",
                     "No stop order or stop-loss level appears in the captures, so how much each trip "
                     "risked before it started cannot be measured.")]
    flags: list[Flag] = []
    missing = [t for t in b.trips if t.stop is None]
    if missing:
        one = len(missing) == 1
        flags.append(Flag("warn", "stops_missing",
                          f"{len(missing)} of {b.count} closed trips {'shows' if one else 'show'} no stop in the "
                          f"captures ({_numbers(missing)}), so how much {'it' if one else 'they'} risked is unknown."))
    elif b.count > 1:
        flags.append(Flag("good", "stops_all", f"All {b.count} closed trips show a stop in the captures."))

    top = b.riskiest
    if top is not None and top.risk_pct is not None:
        where = f"trip {top.number}, {top.symbol}"
        if top.risk_pct >= SEVERE_LOSS_PCT:
            flags.append(Flag("bad", "risk_severe",
                              f"One trip risked {_p(top.risk_pct, 2)}% of the account to its stop ({where})."))
        elif top.risk_pct >= LARGE_LOSS_PCT:
            flags.append(Flag("warn", "risk_large",
                              f"One trip risked {_p(top.risk_pct, 2)}% of the account to its stop ({where}). "
                              "Many traders cap the risk on one trade at 1–2%."))
        elif b.with_stop == 1:
            flags.append(Flag("good", "risk_small",
                              f"The trip with a stop risked {_p(top.risk_pct, 2)}% of the account to it ({where})."))
        else:
            flags.append(Flag("good", "risk_small",
                              f"Planned risk averaged {_p(b.risk_avg_pct, 2)}% of the account per trip and was "
                              f"at most {_p(top.risk_pct, 2)}% ({where})."))

    past = sorted((t for t in b.trips if "past_stop" in t.tags), key=lambda t: t.r_multiple)
    if past:
        worst = past[0]
        flags.append(Flag("warn", "past_stop",
                          f"{len(past)} trip{'s' if len(past) != 1 else ''} lost more than the stop allowed for "
                          f"(worst: trip {worst.number}, {_r_text(worst.r_multiple)}): the exit came beyond the stop level."))
    if b.r_avg is not None:
        flags.append(Flag("info", "average_r",
                          f"Average result {_r_text(b.r_avg)} over the {b.with_stop} trips with a stop "
                          "(R is the net result divided by the planned risk)."))
    return flags
