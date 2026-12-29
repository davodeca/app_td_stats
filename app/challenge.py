"""Checking recorded trades against a challenge's rules.

Pure Python: no database, no web, no model. It reads the same fills as the scoreboard and
the breakdown (analysis.build_trips, scoring.realised_pnl), so a trade counts the same
everywhere. Amounts are the account's change since the challenge began, in dollars.

What the records can and cannot show decides every answer here:

* Closed trades show closed profit and loss, to the minute. A limit broken on closed trades
  alone is certain, whatever the open profit was in between.
* How far a trade went against the player while it was open is not in any picture. A stop
  that the pictures show bounds it; without one, the app says how far the price would have
  had to go to break the rule and asks the player.
* A rule the firm's page leaves open is read the strict way before it counts as held, and
  the lenient way before it counts as broken.

So a check ends as one of STATES, and a challenge is "passed" only when nothing is left open.
A trade outside the rules (held past the close, too large, too short) does not end the account:
its profit does not count, its loss does. That is what most firms do, and it never flatters.
"""
from __future__ import annotations

import re
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Optional, Sequence
from zoneinfo import ZoneInfo

from . import analysis, present, scoring
from .instruments import bare, point_value, root
from .rulebook import releases_between, usd

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)

STATES = {
    "met": "Done",  # a goal reached
    "going": "On the way",  # a goal not reached yet
    "held": "Kept",  # a limit kept, and the records show it
    "broken": "Broken",  # trades outside the rule; their profit does not count
    "failed": "Broken",  # this ended the challenge
    "ask": "Only you know",  # the records cannot show it: the player answers
    "said": "Your word",  # the player answered
    "open": "Not certain",  # the firm's page leaves it open, or it cannot be worked out here
    "info": "Good to know",
}


# ---------------------------------------------------------------------------
# What a symbol is
# ---------------------------------------------------------------------------

MICROS = {"MNQ", "MES", "M2K", "MYM", "MCL", "MNG", "MGC", "SIL", "MHG", "MBT", "MET", "M6E", "M6B", "M6A"}
_COINS = ("BTC", "XBT", "ETH", "SOL", "XRP", "ADA", "DOGE", "BNB", "LTC", "DOT", "AVAX", "LINK", "TRX", "TON",
          "SHIB", "PEPE", "SUI", "APT", "NEAR", "BCH", "XLM", "ATOM", "UNI", "AAVE", "ARB", "OP", "HYPE")
_MONEY = "USD|EUR|GBP|JPY|CHF|AUD|NZD|CAD|SEK|NOK|DKK|PLN|HUF|CZK|TRY|ZAR|MXN|SGD|HKD|CNH|BGN"
_CRYPTO = re.compile(rf"^(?:{'|'.join(_COINS)})(?:USDT|USDC|USD|EUR|BTC|PERP|\.P)*(?:\.P)?$")
_FOREX = re.compile(rf"^(?:{_MONEY})(?:{_MONEY})$")
_METAL = re.compile(r"^(?:XAU|XAG|XPT|XPD|GOLD|SILVER)")
_INDEX = re.compile(r"^(?:US\d{2,3}|NAS\d+|SPX\d*|NDX|DJI|GER\d+|DE\d+|DAX|UK\d+|JP\d+|NI\d+|EU\d+|FR\d+|HK\d+|USTEC|RUT|VIX)")


# What a CFD firm offers in place of a future: the same price under another ticker.
_TWIN = {
    "indices": {"NQ", "MNQ", "ES", "MES", "YM", "MYM", "RTY", "M2K"}, "metals": {"GC", "MGC", "SI", "SIL"},
    "forex": {"6E", "M6E", "6B", "M6B", "6A", "M6A", "6J", "6C", "6S", "6N"}, "crypto": {"MBT", "MET"},
}


def offered(symbol: str, market: str, markets: Sequence[str]) -> str:
    """'yes', 'twin' (the firm has the same market as a CFD, so the trade counts) or 'no'."""
    if not markets or market in markets:
        return "yes"
    if market == "futures" and any(root(symbol) in _TWIN.get(other, ()) for other in markets):
        return "twin"
    return "no"


def market_of(symbol: str) -> str:
    """'futures', 'crypto', 'forex', 'metals', 'indices' or 'stocks', from the ticker alone."""
    if root(symbol):
        return "futures"
    name = bare(symbol)
    if _CRYPTO.match(name):
        return "crypto"
    if _METAL.match(name):
        return "metals"
    if _FOREX.match(name):
        return "forex"
    if _INDEX.match(name):
        return "indices"
    return "stocks"


# ---------------------------------------------------------------------------
# The ledger: one player's trips, ready to be checked
# ---------------------------------------------------------------------------

@dataclass
class Leg:
    """One trip with the money it moved and the size it had, moment by moment."""
    trip: analysis.Trip
    moves: list[tuple[datetime, Decimal]]  # what each fill added to or took from the account
    sizes: list[tuple[datetime, Decimal]]  # the open quantity after each fill
    market: str
    number: int = 0

    @property
    def net(self) -> Decimal:
        return sum((amount for _, amount in self.moves), ZERO)

    @property
    def opened(self) -> datetime:
        return self.trip.opened_at

    @property
    def closed(self) -> Optional[datetime]:
        return self.trip.closed_at

    def label(self) -> str:
        return f"{bare(self.trip.symbol)} {self.trip.side}, {present.short_stamp(self.closed or self.opened)}"


@dataclass
class Ledger:
    legs: list[Leg]
    zone: str  # the zone of the times on the player's charts
    unmatched: int = 0  # closes whose opening is not in the records
    _days: dict = field(default_factory=dict, repr=False)

    def day(self, at: datetime, clock: dict) -> date:
        """The firm's trading day a chart time falls on. A day that starts in the afternoon is
        named after the next date, as exchanges do: Sunday 18:00 belongs to Monday."""
        key = (at, clock["tz"], clock["start"])
        found = self._days.get(key)
        if found is None:
            local, start = self.local(at, clock), time.fromisoformat(clock["start"])
            shifted = local.date()
            if start >= time(12) and local.time() >= start:
                shifted += timedelta(days=1)
            elif start < time(12) and local.time() < start:
                shifted -= timedelta(days=1)
            found = self._days[key] = shifted
        return found

    def local(self, at: datetime, clock: dict) -> datetime:
        """A chart time on the firm's own clock."""
        if clock["tz"] in ("chart", self.zone):
            return at
        return at.replace(tzinfo=ZoneInfo(self.zone)).astimezone(ZoneInfo(clock["tz"])).replace(tzinfo=None)

    def chart(self, local: datetime, clock: dict) -> datetime:
        """The other way: a time on the firm's clock as the player's chart prints it."""
        if clock["tz"] in ("chart", self.zone):
            return local
        return local.replace(tzinfo=ZoneInfo(clock["tz"])).astimezone(ZoneInfo(self.zone)).replace(tzinfo=None)

    @property
    def closed_count(self) -> int:
        return sum(1 for leg in self.legs if leg.closed is not None)


def ledger(fills: Sequence[Any], orders: Sequence[Any], zone: str) -> Ledger:
    """A player's saved fills as legs, in the order they were opened."""
    closed, still_open = analysis.build_trips(fills)
    closures = scoring.pair_fifo(fills)
    closing = {index for trip in closed + still_open for index in trip.exit_fills}
    legs = []
    for trip in closed + still_open:
        if trip.closed_at is not None:
            analysis.attach_levels(trip, fills, orders)
        moves, sizes, open_qty = [], [], ZERO
        for index in trip.fills:
            fill = fills[index]
            if index in trip.exit_fills:
                take = min(Decimal(fill.qty), open_qty)
                open_qty -= take
                moves.append((fill.closing_time, scoring.realised_pnl(fill, closures.get(index)) or ZERO))
            else:
                took = sum((c.closed_qty for c in [closures[index]]), ZERO) if index in closures else ZERO
                open_qty += Decimal(fill.qty) - took
                paid = ZERO if index in closing else Decimal(fill.commission or 0)
                moves.append((fill.closing_time, -paid))
            sizes.append((fill.closing_time, open_qty))
        legs.append(Leg(trip, moves, sizes, market_of(trip.symbol)))
    legs.sort(key=lambda leg: (leg.opened, leg.trip.symbol))
    for number, leg in enumerate(legs, 1):
        leg.number = number
    unmatched = sum(1 for fill in fills if scoring.marked(fill, scoring.OPENED_EARLIER))
    return Ledger(legs, zone, unmatched)


# ---------------------------------------------------------------------------
# The answer
# ---------------------------------------------------------------------------

@dataclass
class Check:
    kind: str
    name: str
    rule: str  # the rule in words
    state: str
    detail: str = ""  # what the records say
    share: Optional[int] = None  # how far along, or how much is used, 0 to 100
    when: Optional[datetime] = None
    legs: list[int] = field(default_factory=list)  # the trades it is about, by number
    unclear: str = ""  # what the firm's page leaves open
    url: str = ""
    ask: str = ""  # the question only the player can answer
    group: str = ""

    @property
    def label(self) -> str:
        return STATES[self.state]


@dataclass
class DayLine:
    day: date
    pnl: Decimal = ZERO
    trades: int = 0
    balance: Decimal = ZERO  # at its end, since the start of the challenge
    floor: Optional[Decimal] = None  # the lowest it was allowed to fall that day
    stopped: bool = False  # the daily limit was reached


@dataclass
class Report:
    size: Decimal
    scale: Decimal
    started: date
    verdict: str = "running"  # running | failed | met | passed
    pnl: Decimal = ZERO
    target: Optional[Decimal] = None
    needed: Optional[Decimal] = None  # the target, raised by a best-day rule where there is one
    days: list[DayLine] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    trades: int = 0
    wins: int = 0
    best_day: Decimal = ZERO
    worst_day: Decimal = ZERO
    drawdown: Decimal = ZERO  # deepest fall of the closed balance from its best point
    floor: Optional[Decimal] = None  # where the account ends, as things stand
    room: Optional[Decimal] = None  # from the balance to that floor
    room_full: Optional[Decimal] = None  # how much room the rule gives at the start
    day_room: Optional[Decimal] = None  # what may still be lost today
    finished: Optional[datetime] = None  # when it was passed or failed
    ended_by: Optional[Check] = None
    not_counted: list[int] = field(default_factory=list)  # trades whose profit does not count
    skipped: list[int] = field(default_factory=list)  # trades opened after the day was stopped
    before: int = 0  # trades opened before the challenge began
    open_legs: list[int] = field(default_factory=list)

    @property
    def goals(self) -> list[Check]:
        return [c for c in self.checks if c.group == "goal"]

    @property
    def limits(self) -> list[Check]:
        return [c for c in self.checks if c.group in ("limit", "records")]

    @property
    def asks(self) -> list[Check]:
        return [c for c in self.checks if c.state == "ask"]

    @property
    def opens(self) -> list[Check]:
        return [c for c in self.checks if c.state == "open"]

    @property
    def said(self) -> list[Check]:
        return [c for c in self.checks if c.state == "said"]

    @property
    def room_share(self) -> Optional[int]:
        """How much of the loss allowance is left, 0 to 100."""
        if self.room is None or not self.room_full:
            return None
        return max(0, min(100, int(self.room / self.room_full * HUNDRED)))

    @property
    def progress(self) -> int:
        """How much of the profit target is made, 0 to 100."""
        aim = self.needed or self.target
        if not aim:
            return 0
        return max(0, min(100, int(self.pnl / aim * HUNDRED)))

    @property
    def level(self) -> str:
        """What stands behind a finished challenge: the records, the player's word, or an open point."""
        if self.opens or self.asks:
            return "open"
        return "declared" if self.said else "measured"


# ---------------------------------------------------------------------------
# The floor
# ---------------------------------------------------------------------------

@dataclass
class Floor:
    """The maximum loss as a level, read strictly and leniently.

    The two differ only where the page leaves something open, or where the floor follows
    open profit, which the records do not show: `lenient` is then the lowest it can be.
    """
    amount: Decimal
    mode: Optional[str]
    lock: Optional[Decimal]
    unclear: bool

    def _at(self, peak: Decimal) -> Decimal:
        level = max(ZERO, peak) - self.amount
        return level if self.lock is None else min(level, self.lock)

    def strict(self, eod_peak: Decimal, closed_peak: Decimal) -> Decimal:
        if self.mode == "static":
            return self._at(max(ZERO, eod_peak)) if self.unclear else -self.amount
        if self.mode in ("live", "closed"):
            return self._at(closed_peak)
        return self._at(eod_peak)

    def lenient(self, eod_peak: Decimal, closed_peak: Decimal) -> Decimal:
        if self.unclear or self.mode in (None, "static"):
            return -self.amount
        return self.strict(eod_peak, closed_peak)


def _floor(rule: Optional[dict], target: Optional[Decimal]) -> Optional[Floor]:
    if not rule or not rule.get("amount"):
        return None
    amount, lock = Decimal(rule["amount"]), rule.get("lock")
    if lock == "target":
        lock = None if target is None else target - amount
    elif lock is not None:
        lock = Decimal(str(lock))
    return Floor(amount, rule.get("mode"), lock, bool(rule.get("unclear")) or rule.get("mode") is None)


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def _stamp(at: Optional[datetime]) -> str:
    return present.short_stamp(at)


def _list(legs: Sequence[Leg], most: int = 3) -> str:
    names = [leg.label() for leg in legs[:most]]
    more = len(legs) - len(names)
    return "; ".join(names) + (f"; and {more} more" if more > 0 else "")


def _crosses(leg: Leg, book: Ledger, clock: dict, at: time, weekday: Optional[int] = None) -> bool:
    """Was the trade open at this time of the firm's day (on this weekday only, if one is given)?"""
    if leg.closed is None:
        return False
    opened, closed = book.local(leg.opened, clock), book.local(leg.closed, clock)
    moment = datetime.combine(opened.date(), at)
    while moment <= closed:
        if opened < moment < closed and (weekday is None or moment.weekday() == weekday):
            return True
        moment += timedelta(days=1)
    return False


def _minis(leg: Leg, micro: int) -> Decimal:
    """What one contract counts as, in minis. A micro is a tenth unless the firm counts otherwise."""
    return ONE / Decimal(micro) if micro and root(leg.trip.symbol) in MICROS else ONE


def _largest(legs: Sequence[Leg], scale: Decimal, micro: int) -> tuple[Decimal, Optional[datetime], list[int]]:
    """The largest position held at one moment, all open trades together, and when."""
    steps = []
    for leg in legs:
        weight, before = _minis(leg, micro) * scale, ZERO
        for at, size in leg.sizes:
            steps.append((at, size * weight - before, leg.number))
            before = size * weight
    steps.sort(key=lambda s: (s[0], s[1]))  # at one moment, what closes goes first
    total, top, when, holders, best = ZERO, ZERO, None, set(), []
    for at, change, number in steps:
        total += change
        holders.add(number)
        if total > top:
            top, when, best = total, at, [number]
    return top, when, best


def _too_large(legs: Sequence[Leg], limit: Decimal, scale: Decimal, micro: int) -> set[int]:
    """The trades that were open while the position was over the limit and took it there."""
    steps = []
    for leg in legs:
        weight, before = _minis(leg, micro) * scale, ZERO
        for at, size in leg.sizes:
            steps.append((at, size * weight - before, leg.number))
            before = size * weight
    steps.sort(key=lambda s: (s[0], s[1]))
    total, over = ZERO, set()
    for _, change, number in steps:
        total += change
        if change > 0 and total > limit:
            over.add(number)
    return over


def run(
    book: Ledger,
    rules: Sequence[dict],
    clock: dict,
    size: Decimal,
    started: date,
    scale: Decimal = ONE,
    markets: Sequence[str] = (),
    gaps: Sequence[str] = (),
    today: Optional[date] = None,
    said: Sequence[str] = (),
    denied: Sequence[str] = (),
    until: Optional[date] = None,
    simple: bool = False,
) -> Report:
    """Check every trade opened on or after `started` (a firm day) against the rules.

    `gaps` are the weeks whose records are not complete, in words. `said` holds the checks the
    player has answered with yes, `denied` those answered with no: a rule they say they broke
    ends the challenge like one the records show broken. `simple` is casual mode: nothing is asked, because nobody's money
    depends on it, and only what closed trades show can end it.
    """
    by: dict[str, dict] = {}
    for rule in rules:
        by.setdefault(rule["k"], rule)
    report = Report(size=Decimal(size), scale=Decimal(scale), started=started)
    scale = Decimal(scale)

    legs = [leg for leg in book.legs if book.day(leg.opened, clock) >= started]
    if until is not None:
        legs = [leg for leg in legs if book.day(leg.opened, clock) <= until]
    report.before = sum(
        1 for leg in book.legs if book.day(leg.opened, clock) < started
        and (leg.closed is None or book.day(leg.closed, clock) >= started)
    )
    lookup = {leg.number: leg for leg in legs}

    target_rule = by.get("target")
    target = Decimal(target_rule["amount"]) if target_rule and target_rule.get("amount") else None
    report.target = report.needed = target
    floor = _floor(by.get("max_loss"), target)
    daily_rule = by.get("daily_loss")
    daily = Decimal(daily_rule["amount"]) if daily_rule and daily_rule.get("amount") else None
    pauses = bool(daily_rule) and daily_rule.get("effect") == "pause"

    outside = _outside(book, legs, by, clock, scale, markets)  # rule -> trades that broke it
    void = {number for numbers in outside.values() for number in numbers}
    void_gain = {n for n in void if lookup[n].net > 0}

    # -- walk through every move of money, in time order ------------------------------------
    steps = sorted(
        ((at, leg.number, amount * scale) for leg in legs for at, amount in leg.moves), key=lambda s: (s[0], s[1])
    )
    counts: dict[date, set[int]] = {}
    balance = eod_peak = closed_peak = ZERO
    line: Optional[DayLine] = None
    stopped_at: Optional[datetime] = None
    failed: Optional[Check] = None
    rooms: dict[int, Decimal] = {}  # trade -> how far down it could go before a limit broke
    risky_mode = False
    previous_trade: Optional[date] = None
    open_now: set[int] = set()
    left = {leg.number: len(leg.moves) for leg in legs}

    def close_day() -> None:
        nonlocal eod_peak
        if line is not None:
            line.balance = balance
            eod_peak = max(eod_peak, balance)

    for at, number, amount in steps:
        leg = lookup[number]
        day = book.day(at, clock)
        if line is None or day != line.day:
            close_day()
            line = DayLine(day)
            report.days.append(line)
            stopped_at = None
            if floor is not None:
                line.floor = floor.lenient(eod_peak, closed_peak)
            gap = _idle(by.get("inactivity"), previous_trade or started, day)
            if gap and not failed:
                failed = gap
                failed.when = at
                break
            previous_trade = day
        if stopped_at is not None and at == leg.opened and number not in open_now and at > stopped_at:
            report.skipped.append(number)
        if number in report.skipped:
            left[number] -= 1
            continue
        first_move = number not in open_now
        open_now.add(number)
        if first_move:
            counts.setdefault(day, set()).add(number)
            line.trades += 1
            spare = [balance - floor.strict(eod_peak, closed_peak)] if floor is not None else []
            if daily is not None:
                spare.append(daily + line.pnl)
            if spare:
                rooms[number] = min(spare)
        left[number] -= 1
        if number in void_gain:
            amount = min(amount, ZERO)  # what it took still counts, what it made does not
        balance += amount
        line.pnl += amount
        closed_peak = max(closed_peak, balance)
        report.drawdown = max(report.drawdown, closed_peak - balance)
        if leg.closed is not None and left[number] == 0:
            open_now.discard(number)

        if floor is not None and balance <= floor.lenient(eod_peak, closed_peak):
            failed = _floor_broken(by["max_loss"], floor, balance, eod_peak, closed_peak, at, leg)
            break
        if floor is not None and balance <= floor.strict(eod_peak, closed_peak):
            risky_mode = True
        if daily is not None and line.pnl <= -daily:
            if pauses:
                if stopped_at is None:
                    stopped_at, line.stopped = at, True
            else:
                failed = _check(by["daily_loss"], "failed", (
                    f"Down {usd(-line.pnl)} on {present.weekday(day)}, over the {usd(daily)} allowed in a day."
                ), when=at, legs=[number])
                break
        if amount and not open_now and _reached(by, report, balance, counts, lookup, started, day):
            report.finished = at
            break
    close_day()

    report.pnl = balance
    report.trades = sum(len(numbers) for numbers in counts.values())
    done = [lookup[n] for numbers in counts.values() for n in numbers if lookup[n].closed is not None]
    report.wins = sum(1 for leg in done if leg.net > 0)
    report.best_day = max((d.pnl for d in report.days), default=ZERO)
    report.worst_day = min((d.pnl for d in report.days), default=ZERO)
    report.open_legs = sorted(n for n in open_now if lookup[n].closed is None)
    report.needed = _needed(by, target, report.best_day)
    report.not_counted = sorted(n for n in void_gain if n in rooms or n in {m for s in counts.values() for m in s})
    if floor is not None:
        report.floor = floor.strict(eod_peak, closed_peak)
        report.room, report.room_full = balance - report.floor, floor.amount

    last = report.days[-1].day if report.days else started
    now = today or last
    if daily is not None:
        spent = report.days[-1].pnl if report.days and report.days[-1].day == now else ZERO
        report.day_room = max(ZERO, daily + spent)
    if failed is None and report.finished is None:
        idle = _idle(by.get("inactivity"), previous_trade or started, now)
        late = _late(by.get("time_limit"), started, now)
        failed = idle or late

    seen = [lookup[n] for numbers in counts.values() for n in sorted(numbers)]
    _answers(report, by, book, clock, seen, outside, rooms, floor, daily, counts, failed, risky_mode, now,
             gaps, set(said), scale, simple, markets)
    for check in report.checks if failed is None else ():
        if check.state in ("ask", "said") and check.kind in denied:
            if check.kind == "records":
                check.state, check.detail = "open", "Some trades are missing. Add them, then answer again."
                continue
            check.state, check.detail = "failed", "You said this rule was broken."
            check.when = report.finished
            failed = failed or check
    if failed is not None:
        report.verdict, report.ended_by = "failed", failed
        report.finished = failed.when
    elif report.finished is not None:
        report.verdict = "passed" if not report.asks and not report.opens else "met"
    return report


def _check(rule: dict, state: str, detail: str = "", **more: Any) -> Check:
    return Check(
        kind=rule["k"], name=rule.get("name", rule["k"]), rule=rule.get("text", ""), state=state, detail=detail,
        unclear=rule.get("unclear") or "", url=rule.get("url", ""), group=rule.get("group", "limit"), **more,
    )


def _floor_broken(rule: dict, floor: Floor, balance: Decimal, eod_peak: Decimal, closed_peak: Decimal,
                  at: datetime, leg: Leg) -> Check:
    level = floor.lenient(eod_peak, closed_peak)
    where = "the starting balance" if level == 0 else (
        f"{usd(-level)} below the start" if level < 0 else f"{usd(level)} above the start")
    state = f"{usd(-balance)} below the start" if balance < 0 else f"{usd(balance)} above the start"
    return _check(rule, "failed", f"The account stood {state} on {_stamp(at)}. The floor was {where}.",
                  when=at, legs=[leg.number])


def _idle(rule: Optional[dict], last: date, day: date) -> Optional[Check]:
    if rule and rule.get("n") and (day - last).days > int(rule["n"]):
        return _check(rule, "failed", (
            f"No trade between {present.day(last)} and {present.day(day)}: {(day - last).days} days, "
            f"and the account closes after {rule['n']}."
        ), when=datetime.combine(last + timedelta(days=int(rule["n"])), time()))
    return None


def _late(rule: Optional[dict], started: date, day: date) -> Optional[Check]:
    if rule and rule.get("n") and (day - started).days > int(rule["n"]):
        end = started + timedelta(days=int(rule["n"]))
        return _check(rule, "failed", f"The {rule['n']} days ended on {present.day(end)}.",
                      when=datetime.combine(end, time()))
    return None


# ---------------------------------------------------------------------------
# Trades outside the rules
# ---------------------------------------------------------------------------

def _outside(book: Ledger, legs: Sequence[Leg], by: dict[str, dict], clock: dict, scale: Decimal,
             markets: Sequence[str]) -> dict[str, list[int]]:
    """Per rule, the trades that broke it. Only what the records prove; a missing time proves nothing."""
    out: dict[str, list[int]] = {}

    def add(kind: str, numbers: Sequence[int]) -> None:
        if numbers:
            out[kind] = sorted(numbers)

    if markets:
        add("market", [leg.number for leg in legs if offered(leg.trip.symbol, leg.market, markets) == "no"])
    timed = [leg for leg in legs if leg.closed is not None and not leg.trip.open_unknown]
    flat = clock.get("flat_by") or clock["start"]
    if by.get("overnight", {}).get("ok") is False:
        add("overnight", [leg.number for leg in timed if _crosses(leg, book, clock, time.fromisoformat(flat))])
    if by.get("weekend", {}).get("ok") is False:
        add("weekend", [leg.number for leg in timed if _crosses(leg, book, clock, time(12), weekday=5)])
    lots = by.get("lots")
    if lots and lots.get("amount"):
        futures = [leg for leg in legs if leg.market == "futures"]
        if lots.get("micro") or lots.get("micro_max"):
            add("lots", sorted(_too_large(futures, Decimal(lots["amount"]), scale, int(lots.get("micro") or 10))))
    least = by.get("hold_time")
    if least and least.get("n"):
        add("hold_time", [leg.number for leg in timed if leg.trip.held < timedelta(seconds=int(least["n"]))])
    risk = by.get("trade_risk")
    if risk and risk.get("amount"):
        add("trade_risk", [
            leg.number for leg in legs
            if leg.trip.risk is not None and leg.trip.risk * scale > Decimal(risk["amount"])
        ])
    news = by.get("news")
    if news and news.get("ok") is False and news.get("minutes"):
        add("news", [n for n, _ in _on_news(book, legs, int(news["minutes"]))])
    return out


def _on_news(book: Ledger, legs: Sequence[Leg], minutes: int) -> list[tuple[int, str]]:
    """Trades opened or closed inside the window around a large US release."""
    if not legs:
        return []
    window = timedelta(minutes=minutes)
    first = min(leg.opened for leg in legs) - window
    last = max(at for leg in legs for at, _ in leg.moves) + window
    dates = releases_between(first, last, book.zone)
    times = [at for at, _ in dates]
    found = []
    for leg in legs:
        moments = [at for at, _ in leg.moves]
        if leg.trip.open_unknown:
            moments = moments[1:]
        for at in moments:
            place = bisect_right(times, at + window)
            hit = next((dates[i] for i in range(max(0, place - 3), place) if abs(dates[i][0] - at) <= window), None)
            if hit:
                found.append((leg.number, hit[1]))
                break
    return found


# ---------------------------------------------------------------------------
# Goals
# ---------------------------------------------------------------------------

def _needed(by: dict[str, dict], target: Optional[Decimal], best: Decimal) -> Optional[Decimal]:
    """The profit it takes: the target, or more when one day is too large a part of it."""
    rule = by.get("consistency")
    if target is None or not rule or rule.get("effect") == "payout" or best <= 0:
        return target
    return max(target, best / (Decimal(str(rule["pct"])) / HUNDRED))


def _spread(by: dict[str, dict], days: Sequence[Decimal]) -> tuple[Decimal, Decimal]:
    """For a rule on the best days together: what they reach, and what they must reach."""
    rule = by["spread"]
    ranked = sorted((d for d in days if d > 0), reverse=True)
    if not ranked:
        return ZERO, ZERO
    rest = sum(ranked[1:1 + int(rule["days"])], ZERO)
    return rest, ranked[0] * Decimal(str(rule["pct"])) / HUNDRED


def _winning(rule: dict, days: Sequence[DayLine]) -> int:
    least = Decimal(rule["min_profit"]) if rule.get("min_profit") else None
    return sum(1 for d in days if (d.pnl >= least if least else d.pnl > 0))


def _reached(by: dict[str, dict], report: Report, balance: Decimal, counts: dict[date, set[int]],
             lookup: dict[int, Leg], started: date, day: date) -> bool:
    """Are all goals reached at this moment, with nothing open?"""
    if report.target is None:
        return False
    best = max((d.pnl for d in report.days), default=ZERO)
    if balance < (_needed(by, report.target, best) or ZERO):
        return False
    if by.get("min_days", {}).get("n") and len(counts) < int(by["min_days"]["n"]):
        return False
    if by.get("win_days", {}).get("n") and _winning(by["win_days"], report.days) < int(by["win_days"]["n"]):
        return False
    if by.get("min_trades", {}).get("n") and sum(len(v) for v in counts.values()) < int(by["min_trades"]["n"]):
        return False
    if by.get("time_min", {}).get("n") and (day - started).days < int(by["time_min"]["n"]):
        return False
    if "spread" in by:
        have, need = _spread(by, [d.pnl for d in report.days])
        if have < need or not need:
            return False
    return True


# ---------------------------------------------------------------------------
# One answer per rule
# ---------------------------------------------------------------------------

def _share(part: Decimal, whole: Decimal) -> int:
    return max(0, min(100, int(part / whole * HUNDRED))) if whole else 0


def _answers(
    report: Report, by: dict[str, dict], book: Ledger, clock: dict, legs: list[Leg], outside: dict[str, list[int]],
    rooms: dict[int, Decimal], floor: Optional[Floor], daily: Optional[Decimal], counts: dict[date, set[int]],
    failed: Optional[Check], risky_mode: bool, now: date, gaps: Sequence[str], said: set[str], scale: Decimal,
    simple: bool, markets: Sequence[str] = (),
) -> None:
    funded = "target" not in by
    lookup = {leg.number: leg for leg in legs}
    used = set(lookup)
    broken = {kind: [n for n in numbers if n in used] for kind, numbers in outside.items()}
    add = report.checks.append

    def ask(rule: dict, question: str, detail: str, about: Sequence[int] = ()) -> None:
        if simple:
            return add(_check(rule, "held", detail))
        state = "said" if rule["k"] in said else "ask"
        add(_check(rule, state, detail, legs=list(about), ask=question))

    if broken.get("market"):
        names = sorted({bare(lookup[n].trip.symbol) for n in broken["market"]})
        add(Check("market", "Instruments", "Only what this firm offers counts.", "broken",
                  f"{_and(names)} cannot be traded there. {_uncounted(len(broken['market']))}",
                  legs=broken["market"], group="limit"))

    twins = sorted({bare(leg.trip.symbol) for leg in legs if offered(leg.trip.symbol, leg.market, markets) == "twin"})
    if twins:
        add(Check("twin", "Instruments", "This account trades CFDs, not futures.", "info",
                  f"{_and(twins)} counts here as the same market under the firm's own ticker.", group="limit"))

    # Goals ------------------------------------------------------------------
    rule = by.get("target")
    if rule:
        if report.target is None:
            add(_check(rule, "open", "Without the amount, this app cannot tell when it is reached."))
        elif report.pnl >= report.target:
            add(_check(rule, "met", f"{usd(report.pnl)} made.", share=100))
        else:
            add(_check(rule, "going", f"{usd(report.pnl)} made, {usd(report.target - report.pnl)} to go.",
                       share=_share(max(ZERO, report.pnl), report.target)))
    rule = by.get("consistency")
    if rule:
        pct = Decimal(str(rule["pct"]))
        if report.best_day <= 0 or report.pnl <= 0:
            add(_check(rule, "going", "No winning day yet."))
        elif rule.get("of") == "target" and rule.get("effect") != "payout":
            limit = (report.target or ZERO) * pct / HUNDRED
            if report.best_day <= limit:
                add(_check(rule, "met", f"Best day {usd(report.best_day)}, under {usd(limit)}.",
                           share=_share(report.best_day, limit)))
            else:
                state = "met" if report.pnl >= (report.needed or ZERO) else "going"
                add(_check(rule, state, f"Best day {usd(report.best_day)} is over {usd(limit)}, so the target "
                           f"rises to {usd(report.needed or ZERO)}."))
        else:
            share = report.best_day / report.pnl * HUNDRED
            need = report.best_day / (pct / HUNDRED)
            if share <= pct:
                add(_check(rule, "met", f"Best day is {share:.0f}% of the profit.", share=_share(share, pct)))
            else:
                add(_check(rule, "going", f"Best day is {share:.0f}% of the profit. It fits once the profit "
                           f"reaches {usd(need)}."))
    rule = by.get("spread")
    if rule:
        have, need = _spread(by, [d.pnl for d in report.days])
        add(_check(rule, "met" if need and have >= need else "going",
                   f"The next best days make {usd(have)} of the {usd(need)} it takes." if need else "No winning day yet.",
                   share=_share(have, need)))
    rule = by.get("min_days")
    if rule and rule.get("n"):
        n = int(rule["n"])
        add(_check(rule, "met" if len(counts) >= n else "going", f"{len(counts)} of {n} days traded." if len(counts) < n else f"{present.plural(len(counts), 'day')} traded, {n} needed.",
                   share=_share(Decimal(len(counts)), Decimal(n))))
    rule = by.get("win_days")
    if rule:
        have, n = _winning(rule, report.days), int(rule["n"])
        add(_check(rule, "met" if have >= n else "going", f"{have} of {n} so far.",
                   share=_share(Decimal(have), Decimal(n))))
    rule = by.get("min_trades")
    if rule:
        n = int(rule["n"])
        add(_check(rule, "met" if report.trades >= n else "going", f"{report.trades} of {n} trades.",
                   share=_share(Decimal(report.trades), Decimal(n))))
    rule = by.get("time_min")
    if rule:
        n, been = int(rule["n"]), (now - report.started).days
        add(_check(rule, "met" if been >= n else "going", f"{been} of {n} days." if been < n else f"{present.plural(been, 'day')} so far, {n} needed.", share=_share(Decimal(been), Decimal(n))))
    if "score" in by:
        add(_check(by["score"], "open", "Only the firm can work this out."))

    # Limits -----------------------------------------------------------------
    unseen, bounded = _unseen(legs, rooms, scale)
    rule = by.get("max_loss")
    if rule:
        if failed is not None and failed.kind == "max_loss":
            add(failed)
        elif floor is None:
            add(_check(rule, "open", "Without the amount, this app cannot check it."))
        else:
            used_part = _share(floor.amount - max(ZERO, report.room or ZERO), floor.amount)
            detail = f"{usd(max(ZERO, report.room or ZERO))} of room left."
            if risky_mode:
                add(_check(rule, "open", "Read the strict way, this was broken; read the other way, it was not. "
                           "The firm's page does not settle it.", share=used_part))
            elif unseen and not simple:
                add(_check(rule, "said" if "max_loss" in said else "ask", detail + " " + _far(unseen, rooms, scale),
                           share=used_part, legs=[leg.number for leg in unseen],
                           ask="Did every one of these trades stay above that while it was open?"))
            else:
                more = " The stops on your charts show open trades never came close." if bounded and not simple else ""
                add(_check(rule, "held", detail + more, share=used_part))
    rule = by.get("daily_loss")
    if rule:
        stopped = [d for d in report.days if d.stopped]
        if failed is not None and failed.kind == "daily_loss":
            add(failed)
        elif daily is None:
            add(_check(rule, "open", "Without the amount, this app cannot check it."))
        else:
            worst = -min(report.worst_day, ZERO)
            detail = f"Worst day {usd(-worst)} of {usd(daily)}." if worst else "No losing day yet."
            if stopped:
                detail += (f" You would have been stopped on {_and([present.day(d.day) for d in stopped])}"
                           + (f"; {_count(len(report.skipped), 'later trade')} that day did not count." if report.skipped else "."))
            if unseen and not simple:
                add(_check(rule, "said" if "daily_loss" in said else "ask",
                           detail + " How far open trades went down is not in the pictures.",
                           share=_share(worst, daily), legs=[leg.number for leg in unseen],
                           ask="Did no day reach the limit with open trades counted?"))
            else:
                add(_check(rule, "held", detail, share=_share(worst, daily)))
    rule = by.get("open_loss")
    if rule and rule.get("amount"):
        most = Decimal(rule["amount"])
        over = [leg for leg in legs if leg.closed is not None and -leg.net * scale > most]
        loose = [leg for leg in legs if leg.trip.risk is None or leg.trip.risk * scale > most]
        if over:
            add(_check(rule, "broken", f"Closed for more than {usd(most)} of loss: {_list(over)}.",
                       legs=[leg.number for leg in over]))
        elif loose:
            ask(rule, "Were your open trades together never down more than this?",
                f"The pictures show no stop that proves it for {_count(len(loose), 'trade')}.",
                [leg.number for leg in loose])
        else:
            add(_check(rule, "held", "Every stop on your charts stayed inside it."))
    for kind, done, wrong in (
        ("overnight", "Every trade closed the same day.", "held past the close"),
        ("weekend", "Nothing stayed open over a weekend.", "held over the weekend"),
        ("hold_time", "No trade was shorter.", "shorter than allowed"),
        ("trade_risk", "No planned risk was larger.", "risked more than allowed"),
    ):
        rule = by.get(kind)
        if not rule or rule.get("ok"):
            continue
        if broken.get(kind):
            hit = [lookup[n] for n in broken[kind]]
            add(_check(rule, "broken", f"{_count(len(hit), 'trade')} {wrong}: {_list(hit)}. {_uncounted(len(hit))}",
                       legs=broken[kind]))
            continue
        blind = [leg for leg in legs if leg.trip.open_unknown]
        if kind == "trade_risk":
            blind = [leg for leg in legs if leg.trip.risk is None]
        if blind:
            what = "no picture shows when it was opened" if kind != "trade_risk" else "no stop is shown"
            ask(rule, "Did you keep to this on these trades?", f"For {_count(len(blind), 'trade')} {what}.",
                [leg.number for leg in blind])
        else:
            add(_check(rule, "held", done))
    rule = by.get("lots")
    if rule and rule.get("amount"):
        micro = int(rule.get("micro") or 10)
        futures = [leg for leg in legs if leg.market == "futures"]
        if rule.get("micro") or rule.get("micro_max"):
            top, when, _ = _largest(futures, scale, micro)
            most = Decimal(rule["amount"])
            if broken.get("lots"):
                add(_check(rule, "broken", f"The largest position was {present.number(top)} minis, on {_stamp(when)}. "
                           f"{_uncounted(len(broken['lots']))}", when=when, legs=broken["lots"], share=100))
            else:
                add(_check(rule, "held", f"Largest position {present.number(top.normalize())} minis." if top else "No futures trade yet.",
                           share=_share(top, most)))
        else:
            ask(rule, "Did you stay under this lot size?", "Lots are counted differently on your paper account.")
    rule = by.get("stop_loss")
    if rule:
        bare_legs = [leg for leg in legs if leg.trip.stop is None]
        if bare_legs:
            ask(rule, "Did each of these trades have a stop in time?",
                f"No stop is shown for {_count(len(bare_legs), 'trade')}.", [leg.number for leg in bare_legs])
        else:
            ask(rule, "Was each stop set in time?", "A stop is shown for every trade, but not when it was set.")
    rule = by.get("hold_average")
    if rule:
        held = [leg.trip.held for leg in legs if leg.trip.held is not None]
        if held:
            mean = sum(held, timedelta()) / len(held)
            enough = mean >= timedelta(seconds=int(rule["n"]))
            add(_check(rule, "held" if enough else "broken", f"Yours last {present.hold(mean)} on average."))
        else:
            add(_check(rule, "going", "No closed trade yet."))
    rule = by.get("news")
    if rule and not rule.get("ok"):
        minutes = int(rule.get("minutes") or 0)
        near = _on_news(book, legs, minutes or 5)
        if near and minutes:
            what = _and(sorted({name for _, name in near}))
            add(_check(rule, "broken", f"{_count(len(near), 'trade')} on {what}. {_uncounted(len(near))}",
                       legs=[n for n, _ in near]))
        else:
            hint = (f"{_count(len(near), 'trade')} stood within 5 minutes of {_and(sorted({n for _, n in near}))}."
                    if near else "No trade was on the big US releases this app knows.")
            ask(rule, "Did you keep away from the firm's own news list?", hint + " The firm's list can hold more.",
                [n for n, _ in near])
    if "news_share" in by:
        ask(by["news_share"], "Have you left out profit made around news?", "The app does not split profit around news.")
    rule = by.get("inactivity")
    if rule:
        if failed is not None and failed.kind == "inactivity":
            add(failed)
        else:
            last = max(counts) if counts else report.started
            left = int(rule["n"]) - (now - last).days
            done = report.finished is not None
            add(_check(rule, "held", "Never away that long." if done else
                       f"Last trade {present.day(last)}. The next is due within {_count(max(0, left), 'day')}."
                       if counts else f"The first trade is due within {_count(max(0, left), 'day')}."))
    rule = by.get("time_limit")
    if rule and rule.get("n"):
        if failed is not None and failed.kind == "time_limit":
            add(failed)
        else:
            left = int(rule["n"]) - (now - report.started).days
            add(_check(rule, "held", f"{_count(max(0, left), 'day')} left.",
                       share=_share(Decimal((now - report.started).days), Decimal(rule["n"]))))
    rule = by.get("conduct")
    if rule:
        ask(rule, "Did you trade without any of this?", "How a trade was placed is not in the pictures.")

    # The records themselves --------------------------------------------------
    if not simple:
        if gaps or report.before or book.unmatched and any(leg.trip.open_unknown for leg in legs):
            told = "; ".join(gaps) if gaps else "Some trades began before your records do"
            rule = {"k": "records", "name": "Complete records", "group": "records",
                    "text": "Every trade of this time must be in the app."}
            ask(rule, "Are all your trades of this time in the app?", told + ".")
        if clock.get("unclear"):
            add(Check("clock", "The firm's day", "When its day starts decides which day a trade falls on.", "info",
                      f"{clock['unclear']} This app uses {clock['start']}, {clock['tz'].split('/')[-1].replace('_', ' ')}.",
                      group="records"))
    if funded:
        for check in report.goals:
            check.name = f"{check.name} (for a payout)" if "payout" not in check.name else check.name


def _unseen(legs: Sequence[Leg], rooms: dict[int, Decimal], scale: Decimal) -> tuple[list[Leg], bool]:
    """Trades that could have broken a limit while open without the records showing it.

    A stop seen on the chart bounds a trade when even being stopped out would have left room.
    Returns those without such a stop, and whether any trade was bounded by one.
    """
    loose, bounded = [], False
    for leg in legs:
        room = rooms.get(leg.number)
        if room is None:
            continue
        if leg.trip.risk is not None and leg.trip.risk * scale < room:
            bounded = True
        else:
            loose.append(leg)
    return loose, bounded


def _far(legs: Sequence[Leg], rooms: dict[int, Decimal], scale: Decimal) -> str:
    """The tightest of these trades, in money and in price: what the player has to remember."""
    leg = min(legs, key=lambda one: rooms[one.number])
    room = rooms[leg.number]
    worth = leg.trip.peak * point_value(leg.trip.symbol) * scale
    points = room / worth if worth else None
    price = f", {present.number(points.quantize(Decimal('0.01')))} points against you" if points is not None else ""
    return (f"{_count(len(legs), 'trade')} without a stop on the chart. The tightest was {leg.label()}: "
            f"it would have broken the rule at {usd(-room)} open{price}.")


def _count(n: int, noun: str) -> str:
    return present.plural(n, noun)


def _uncounted(n: int) -> str:
    return "Its profit does not count; a loss does." if n == 1 else "Their profit does not count; losses do."


def _and(words: Sequence[str]) -> str:
    words = list(words)
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1] if words else ""
