"""Which challenges suit the way a player really trades, and how one would likely go.

Pure Python over the same ledger as challenge.py. Two kinds of answers, kept apart:

* measured: what the recorded trades would have done, started on each day they were traded;
* estimated: what may happen next if coming days look like the recorded ones. Only with
  enough trades (MIN_TRADES over MIN_DAYS), always called an estimate.

Profit and win rate alone never decide. The size of the bad days, the deepest fall, holding
times, position size, one big day carrying the rest, and what is traded weigh as much.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Optional, Sequence

import numpy as np

from . import challenge, present, rulebook
from .challenge import HUNDRED, ONE, ZERO, Ledger, Report
from .rulebook import Firm, Program, Size, Stage, short_usd, usd

MIN_TRADES = 30  # closed trades before an estimate is shown
MIN_DAYS = 10  # and the days they are spread over
MIN_ADVICE = 10  # closed trades before a challenge is called suitable or not
PATHS = 1000
MOST_DAYS = 90  # trading days an estimate looks ahead when the firm sets no limit

FITS = {"good": "Suits you", "possible": "Possible", "poor": "Not yet"}


# ---------------------------------------------------------------------------
# Measured: started on any of the recorded days
# ---------------------------------------------------------------------------

@dataclass
class Starts:
    reached: int = 0
    failed: int = 0
    unfinished: int = 0
    days: list[int] = field(default_factory=list)  # trading days it took, where it was reached
    causes: dict[str, int] = field(default_factory=dict)  # the rule that ended it -> how often

    @property
    def total(self) -> int:
        return self.reached + self.failed + self.unfinished

    @property
    def decided(self) -> int:
        return self.reached + self.failed

    @property
    def typical_days(self) -> Optional[int]:
        return sorted(self.days)[len(self.days) // 2] if self.days else None


def trading_days(book: Ledger, clock: dict) -> list[date]:
    return sorted({book.day(leg.opened, clock) for leg in book.legs})


def starts(book: Ledger, rules: Sequence[dict], clock: dict, size: Decimal, scale: Decimal,
           markets: Sequence[str], today: Optional[date] = None, most: int = 60) -> Starts:
    """The challenge begun on each of the player's trading days; with more than `most`, evenly spread ones."""
    out = Starts()
    days = trading_days(book, clock)
    if len(days) > most:
        days = [days[i * (len(days) - 1) // (most - 1)] for i in range(most)]
    for day in days:
        report = challenge.run(book, rules, clock, size, day, scale, markets, today=today, simple=True)
        if report.verdict in ("passed", "met"):
            out.reached += 1
            out.days.append(sum(1 for d in report.days if d.trades))
        elif report.verdict == "failed":
            out.failed += 1
            name = report.ended_by.name
            out.causes[name] = out.causes.get(name, 0) + 1
        else:
            out.unfinished += 1
    return out


# ---------------------------------------------------------------------------
# Estimated: days drawn again from the recorded ones
# ---------------------------------------------------------------------------

@dataclass
class Odds:
    passed: int  # percent, rounded to 5: finer would pretend to know more
    failed: int
    unfinished: int
    days: Optional[int]  # trading days a typical pass took
    from_trades: int
    from_days: int

    @property
    def words(self) -> str:
        if self.passed <= 5:
            return "Unlikely as you trade now"
        if self.passed >= 95:
            return "Very likely as you trade now"
        return f"About {self.passed} in 100"


def enough(book: Ledger, clock: dict) -> bool:
    return book.closed_count >= MIN_TRADES and len(trading_days(book, clock)) >= MIN_DAYS


def _day_results(book: Ledger, by: dict[str, dict], clock: dict, scale: Decimal,
                 markets: Sequence[str]) -> list[list[float]]:
    """Per recorded trading day, the money each close moved, with trades outside the rules
    counted the way the engine counts them (a loss, never a gain)."""
    outside = challenge._outside(book, book.legs, by, clock, scale, markets)
    void = {n for numbers in outside.values() for n in numbers}
    days: dict[date, list] = {day: [] for day in trading_days(book, clock)}
    for leg in book.legs:
        wasted = leg.number in void and leg.net > 0
        for at, amount in leg.moves:
            days.setdefault(book.day(at, clock), []).append((at, float((min(amount, ZERO) if wasted else amount) * scale)))
    return [[amount for _, amount in sorted(moves, key=lambda m: m[0])] for _, moves in sorted(days.items())]


def odds(book: Ledger, rules: Sequence[dict], clock: dict, scale: Decimal, markets: Sequence[str],
         begun: Optional[Report] = None, seed: int = 7) -> Optional[Odds]:
    """The share of made-up futures that reach the goals before breaking a limit.

    Each future strings together days drawn at random from the recorded ones. With `begun`,
    the futures continue from where a running challenge stands. None without enough trades,
    or when the target is not known.
    """
    by: dict[str, dict] = {}
    for rule in rules:
        by.setdefault(rule["k"], rule)
    if not enough(book, clock) or not by.get("target", {}).get("amount"):
        return None
    target = float(by["target"]["amount"])
    floor = challenge._floor(by.get("max_loss"), Decimal(by["target"]["amount"]))
    daily_rule = by.get("daily_loss") or {}
    daily = float(daily_rule["amount"]) if daily_rule.get("amount") else None
    pauses = daily_rule.get("effect") == "pause"

    recorded = _day_results(book, by, clock, scale, markets)
    gain, low, high, drop, dead, count = [], [], [], [], [], []
    for moves in recorded:
        run = best = 0.0
        lowest = highest = fall = 0.0
        broke = False
        for amount in moves:
            run += amount
            highest, lowest, best = max(highest, run), min(lowest, run), max(best, run)
            fall = max(fall, best - run)
            if daily is not None and run <= -daily:
                broke = not pauses
                break
        gain.append(run), low.append(lowest), high.append(highest), drop.append(fall), dead.append(broke), count.append(len(moves))
    gain, low, high, drop = (np.array(x) for x in (gain, low, high, drop))
    dead, count = np.array(dead), np.array(count)

    done_days = len(begun.days) if begun else 0
    limit = by.get("time_limit", {}).get("n")
    pace = _pace(book, clock)  # trading days a calendar day, to turn a time limit into trading days
    ahead = MOST_DAYS if not limit else max(1, min(MOST_DAYS, int(int(limit) * pace)))
    draw = np.random.default_rng(seed).integers(0, len(gain), size=(PATHS, ahead))

    money = np.full(PATHS, float(begun.pnl) if begun else 0.0)
    eod = np.full(PATHS, max([float(d.balance) for d in begun.days] + [0.0]) if begun else 0.0)
    top = np.full(PATHS, max(float(begun.pnl + begun.drawdown), 0.0) if begun else 0.0)
    best_day = np.full(PATHS, float(begun.best_day) if begun else 0.0)
    wins = np.full(PATHS, challenge._winning(by["win_days"], begun.days) if begun and "win_days" in by else 0)
    trades = np.full(PATHS, begun.trades if begun else 0)
    live = np.ones(PATHS, bool)
    passed = np.zeros(PATHS, bool)
    when = np.zeros(PATHS)
    amount = float(floor.amount) if floor else None
    lock = float(floor.lock) if floor and floor.lock is not None else None
    trailing = floor is not None and floor.mode in ("eod", "live", "closed")
    intraday = floor is not None and floor.mode in ("live", "closed")
    share = None
    rule = by.get("consistency")
    if rule and rule.get("effect") != "payout":
        share = float(rule["pct"]) / 100
    least = float(by["win_days"]["min_profit"]) if by.get("win_days", {}).get("min_profit") else 0.01

    for step in range(ahead):
        pick = draw[:, step]
        if floor is not None:
            level = (np.maximum(top if intraday else eod, 0) if trailing else 0.0) - amount
            if lock is not None:
                level = np.minimum(level, lock)
            broke = money + low[pick] <= level
            if intraday:
                broke |= (drop[pick] >= amount) & ((lock is None) | (level < (lock or 0)))
            live &= ~(broke & live)
        live &= ~(dead[pick] & live)
        top = np.maximum(top, money + high[pick])
        money = np.where(live, money + gain[pick], money)
        eod = np.maximum(eod, money)
        best_day = np.maximum(best_day, np.where(live, gain[pick], 0))
        wins = wins + (live & (gain[pick] >= least))
        trades = trades + np.where(live, count[pick], 0)
        need = np.full(PATHS, target) if share is None else np.maximum(target, best_day / share)
        ok = live & (money >= need) & (done_days + step + 1 >= int(by.get("min_days", {}).get("n") or 0))
        ok &= wins >= int(by.get("win_days", {}).get("n") or 0)
        ok &= trades >= int(by.get("min_trades", {}).get("n") or 0)
        when[ok] = step + 1
        passed |= ok
        live &= ~ok
        if not live.any():
            break
    failed = ~passed & ~live
    good, bad = _five(passed.mean()), _five(failed.mean())
    return Odds(good, bad, max(0, 100 - good - bad), int(np.median(when[passed])) if passed.any() else None,
                book.closed_count, len(recorded))


def _five(share: float) -> int:
    return int(round(float(share) * 20) * 5)


def _pace(book: Ledger, clock: dict) -> float:
    days = trading_days(book, clock)
    if len(days) < 2:
        return 1.0
    return min(1.0, len(days) / ((days[-1] - days[0]).days + 1))


# ---------------------------------------------------------------------------
# Fit: does this challenge suit this trader?
# ---------------------------------------------------------------------------

@dataclass
class Point:
    good: bool
    text: str
    fix: str = ""  # what would have to change


@dataclass
class Fit:
    firm: Firm
    program: Program
    size: Size
    scale: Decimal
    level: str  # good | possible | poor
    points: list[Point]
    starts: Starts
    rank: float = 0.0

    @property
    def label(self) -> str:
        return FITS[self.level]

    @property
    def why(self) -> list[Point]:
        return [p for p in self.points if p.good]

    @property
    def problems(self) -> list[Point]:
        return [p for p in self.points if not p.good]


@dataclass
class Habits:
    """What a player's trades look like, worked out once and compared with every challenge."""
    trades: int
    net: Decimal
    days: int
    average_day: Decimal
    with_stop: int
    symbols: list[str]
    a_day: float = 0.0  # trades on a day they trade
    a_week: float = 0.0  # days with a trade in a week
    held: Optional[timedelta] = None  # the median trade
    worst_day: Decimal = ZERO
    fall: Decimal = ZERO  # the deepest fall from a best balance, over closed fills
    best_share: Optional[int] = None  # the best day's part of the profit, in percent
    overnight: int = 0  # trades still open on the next day

    @property
    def held_words(self) -> str:
        return present.hold(self.held) if self.held is not None else ""

    @property
    def style(self) -> str:
        """From how long the middle trade lasts and how often one stays open overnight."""
        if self.held is None:
            return ""
        if self.overnight * 3 >= self.trades:
            return "Swing trading"
        return "Scalping" if self.held < timedelta(minutes=5) else "Day trading"


def habits(book: Ledger, clock: Optional[dict] = None) -> Habits:
    done = [leg for leg in book.legs if leg.closed is not None]
    days = trading_days(book, clock or rulebook.CASUAL_CLOCK)
    net = sum((leg.net for leg in done), ZERO)
    names: dict[str, int] = {}
    for leg in done:
        names[leg.trip.symbol] = names.get(leg.trip.symbol, 0) + 1
    clock = clock or rulebook.CASUAL_CLOCK
    pnls: dict[date, Decimal] = {}
    level = top = fall = ZERO
    for at, amount in sorted((m for leg in book.legs for m in leg.moves), key=lambda m: m[0]):
        pnls[book.day(at, clock)] = pnls.get(book.day(at, clock), ZERO) + amount
        level += amount
        top = max(top, level)
        fall = max(fall, top - level)
    held = sorted(leg.trip.held for leg in done if leg.trip.held is not None)
    best = max(pnls.values(), default=ZERO)
    span = (days[-1] - days[0]).days + 1 if days else 0
    return Habits(
        len(done), net, len(days), net / len(days) if days else ZERO,
        sum(1 for leg in done if leg.trip.risk is not None), sorted(names, key=lambda s: -names[s]),
        len(done) / len(days) if days else 0.0, min(7.0, 7 * len(days) / span) if span >= 7 else float(len(days)),
        held[len(held) // 2] if held else None, min(pnls.values(), default=ZERO), fall,
        round(best / net * HUNDRED) if net > 0 and best > 0 else None,
        sum(1 for leg in done if book.day(leg.opened, clock) != book.day(leg.closed, clock)),
    )


def right_scale(size: Decimal, equity: Decimal) -> Decimal:
    """Trades count as they are on an account of about the same size, and in proportion on another."""
    if not equity or Decimal("0.8") <= size / equity <= Decimal("1.25"):
        return ONE
    return (size / equity).quantize(Decimal("0.0001"))


def fit(book: Ledger, firm: Firm, program: Program, equity: Decimal, today: Optional[date] = None,
        size: Optional[Size] = None, tries: int = 60) -> Optional[Fit]:
    """How the first test of a plan suits these trades. None with too few trades to say.
    `tries` is on how many start days it is replayed; 0 leaves that part out."""
    if book.closed_count < MIN_ADVICE:
        return None
    size = size or program.size_near(equity)
    stage = program.first
    rules = rulebook.rules_for(firm, program, stage, size)
    by = {}
    for rule in rules:
        by.setdefault(rule["k"], rule)
    clock, scale = program.clock, right_scale(size.size, equity)
    done = [leg for leg in book.legs if leg.closed is not None]
    total = len(done)
    points: list[Point] = []
    hard = soft = 0

    has = {leg.number: challenge.offered(leg.trip.symbol, leg.market, program.markets) for leg in done}
    foreign = [leg for leg in done if has[leg.number] == "no"]
    if foreign:
        share = round(100 * len(foreign) / total)
        names = sorted({challenge.bare(leg.trip.symbol) for leg in foreign})[:3]
        points.append(Point(False, f"{share}% of your trades are in {', '.join(names)}, which you cannot trade there.",
                            f"Trade only {', '.join(program.market_names).lower()}."))
        hard += share >= 50
        soft += share < 50
    elif "twin" in has.values():
        points.append(Point(True, "It trades CFDs. Your futures exist there as the same markets under other tickers."))
    else:
        points.append(Point(True, "Everything you trade is offered there."))

    outside = challenge._outside(book, done, by, clock, scale, program.markets)
    count = lambda kind: len(outside.get(kind, ()))

    pnls: dict[date, Decimal] = {}
    lows: dict[date, Decimal] = {}
    for leg in book.legs:
        for at, amount in leg.moves:
            day = book.day(at, clock)
            pnls[day] = pnls.get(day, ZERO) + amount * scale
            lows[day] = min(lows.get(day, ZERO), pnls[day])
    worst = -min(lows.values(), default=ZERO)
    best = max(pnls.values(), default=ZERO)

    daily = by.get("daily_loss", {})
    if daily.get("amount"):
        limit = Decimal(daily["amount"])
        hit = sum(1 for low in lows.values() if low <= -limit)
        if hit:
            soft_end = daily.get("effect") == "pause"
            points.append(Point(False, f"{present.plural(hit, 'day')} of {len(lows)} lost {usd(limit)} or more"
                                + (", which stops you for the day." if soft_end else ", which ends the account."),
                                f"Stop for the day at about {usd((limit * Decimal('0.6')).quantize(ONE))} lost."))
            if soft_end:
                soft += 1
            else:
                hard += 1
        elif worst * 2 <= limit:
            points.append(Point(True, f"Your worst day lost {usd(worst)}, half the {usd(limit)} daily limit or less."))
        else:
            points.append(Point(True, f"No day reached the {usd(limit)} daily limit. The worst lost {usd(worst)}."))
    elif by.get("max_loss"):
        points.append(Point(True, "There is no daily limit, so one bad day costs room but not the account."))

    top = level = fall = ZERO
    spare = 0.0
    for at, amount in sorted((m for leg in book.legs for m in leg.moves), key=lambda m: m[0]):
        level += amount * scale
        top = max(top, level)
        fall = max(fall, top - level)
    floor = by.get("max_loss", {})
    if floor.get("amount"):
        room = Decimal(floor["amount"])
        spare = float(max(ZERO, room - fall) / room)
        moving = floor.get("mode") in ("eod", "live", "closed")
        if fall >= room:
            points.append(Point(False, f"Your deepest fall was {usd(fall)}. This account ends at {usd(room)}"
                                + (" below its best." if moving else "."),
                                f"Trade smaller, about {max(1, int(room / fall * 60))}% of your usual size."))
            hard += 1
        elif fall * 2 <= room:
            points.append(Point(True, f"Your deepest fall was {usd(fall)}, well inside the {usd(room)} allowed."))
        else:
            points.append(Point(False, f"Your deepest fall was {usd(fall)} of the {usd(room)} allowed. That leaves little room.",
                                "Risk less on each trade."))
            soft += 1
    else:
        points.append(Point(False, "Its page does not print the maximum loss for this size, so the most important limit is unknown.",
                            "Look at the firm's checkout."))
        soft += 2

    for kind, what, change in (
        ("overnight", "stayed open past its close", "Close everything before the end of its day."),
        ("weekend", "stayed open over a weekend", "Close everything on Friday."),
        ("lots", "took you over its largest position", f"Stay under {_lots(by)}."),
        ("hold_time", "ended faster than allowed", "Let trades run longer."),
        ("trade_risk", "risked more than it allows", "Bring stops closer or trade smaller."),
        ("news", "opened or closed on big US news", "Wait until the minutes around the release are over."),
    ):
        n = count(kind)
        if n:
            share = n / total
            points.append(Point(False, f"{present.plural(n, 'trade')} of {total} {what}.", change))
            hard += share >= 0.34
            soft += share < 0.34
    holds = sorted(leg.trip.held for leg in done if leg.trip.held is not None)
    longer = by.get("hold_average", {}).get("n")
    if longer and holds and sum(holds, timedelta()) / len(holds) < timedelta(seconds=int(longer)):
        points.append(Point(False, f"Your trades last {present.hold(sum(holds, timedelta()) / len(holds))} on average. It asks for {present.hold(timedelta(seconds=int(longer)))}.",
                            "Let trades run longer."))
        hard += 1
    on = trading_days(book, clock)
    idle = max(((b - a).days for a, b in zip(on, on[1:])), default=0)
    quiet = by.get("inactivity", {}).get("n")
    if quiet and idle > int(quiet):
        points.append(Point(False, f"You once went {idle} days without a trade. It closes an account after {quiet}.", "Place a small trade now and then."))
        soft += 1
    wins = by.get("win_days", {})
    if wins.get("n") and wins.get("min_profit") and Decimal(wins["min_profit"]) > 0 and pnls:
        least = Decimal(wins["min_profit"])
        good_days = sum(1 for v in pnls.values() if v >= least)
        if good_days * 5 < len(pnls):
            points.append(Point(False, f"It asks for {wins['n']} days of {usd(least)} or more. {good_days} of your {len(pnls)} days made that.",
                                "Fewer, better days count more there."))
            soft += 1
    if not count("lots") and by.get("lots", {}).get("amount") and any(leg.market == "futures" for leg in done):
        points.append(Point(True, f"Your largest position fits under its limit of {_lots(by)}."))

    rule = by.get("consistency")
    net = sum((leg.net for leg in done), ZERO) * scale
    if rule and rule.get("effect") != "payout" and net > 0 and best > 0:
        pct = Decimal(str(rule["pct"]))
        base = net if rule.get("of") != "target" or not by["target"].get("amount") else Decimal(by["target"]["amount"])
        part = best / base * HUNDRED
        if part > pct:
            points.append(Point(False, f"Your best day made {usd(best)}, more than the {pct:g}% one day may be.",
                                "Take profits more evenly. A bigger total also cures it."))
            soft += 1
        else:
            points.append(Point(True, "Your profit is spread over days as its best-day rule asks."))

    average = net / len(pnls) if pnls else ZERO
    target = Decimal(by["target"]["amount"]) if by.get("target", {}).get("amount") else None
    if net <= 0:
        points.append(Point(False, f"Over {present.plural(total, 'trade')} you are down {usd(-net)}. No target is reached that way.",
                            "Find what loses first: the Breakdown lists it."))
        hard += 1
    elif target is not None:
        need = int((target / average).to_integral_value(rounding="ROUND_CEILING"))
        limit = by.get("time_limit", {}).get("n")
        if limit and need > int(int(limit) * _pace(book, clock)):
            points.append(Point(False, f"At {usd(average)} a day it takes about {need} trading days, more than its {limit} days hold.",
                                "Pick a plan without a time limit."))
            soft += 1
        else:
            points.append(Point(True, f"At your average of {usd(average)} a trading day, the {usd(target)} target takes about "
                                f"{present.plural(need, 'day')}."))
    else:
        points.append(Point(False, "Its page does not print the profit target, so this is only part of the picture.", "Look at the firm's checkout."))
        soft += 1

    stops = sum(1 for leg in done if leg.trip.risk is not None)
    if (by.get("stop_loss") or by.get("open_loss") or by.get("trade_risk")) and stops * 2 < total:
        points.append(Point(False, f"Only {stops} of {total} trades show a stop, and its rules lean on stops.",
                            "Set the stop with the order."))
        soft += 1

    tried = starts(book, rules, clock, size.size, scale, program.markets, today, tries) if tries else Starts()
    if tried.decided:
        good = tried.reached >= tried.failed and tried.reached > 0
        points.insert(0, Point(good, f"Started on {tried.total} different days of yours, {_times(tried)}."))
        if tried.failed > tried.reached:
            hard += tried.failed > 2 * tried.reached
            soft += 1
    level_ = "poor" if hard else "good" if soft <= 1 and (not tries or tried.reached and tried.reached >= tried.failed) else "possible"
    decided = tried.reached / tried.decided if tried.decided else 0.4
    rank = {"good": 200, "possible": 100, "poor": 0}[level_] + 60 * decided + 20 * spare - 12 * soft - 25 * hard
    if net > 0 and target is not None:
        rank -= min(60, float(target / average)) / 4  # of two that fit, the one sooner reached
    rank -= 10 * ("twin" in has.values())  # then the one that trades the very same contracts
    rank -= 6 * abs(math.log2(float(size.size / equity))) if equity > 0 else 0  # and an account of their own size
    return Fit(firm, program, size, scale, level_, points, tried, rank)


def _lots(by: dict[str, dict]) -> str:
    rule = by.get("lots", {})
    if not rule.get("amount"):
        return "its limit"
    return f"{present.number(Decimal(rule['amount']))} mini" + ("" if Decimal(rule["amount"]) == 1 else "s") if rule.get("micro") or rule.get("micro_max") else f"{rule['amount']} lots"


def _times(tried: Starts) -> str:
    won = "the target was " + ("never reached" if not tried.reached else f"reached {present.plural(tried.reached, 'time')}")
    lost = "the account " + ("never lost" if not tried.failed else f"lost {present.plural(tried.failed, 'time')}")
    return f"{won} and {lost}" + (f" ({tried.unfinished} were still open at the end)" if tried.unfinished else "")


def recommend(book: Ledger, equity: Decimal, today: Optional[date] = None, closely: int = 12) -> list[Fit]:
    """Every open plan with a test, best fit first. The first `closely` of them are also replayed
    from many start days, which decides their order among themselves."""
    plans = [(firm, program) for firm in rulebook.firms().values() if firm.status == "open"
             for program in firm.programs if program.tests]
    fits = [f for f in (fit(book, firm, program, equity, today, tries=0) for firm, program in plans) if f]
    fits.sort(key=lambda f: -f.rank)
    near = [fit(book, f.firm, f.program, equity, today, f.size, tries=20) for f in fits[:closely]]
    return sorted(near, key=lambda f: -f.rank) + fits[closely:]
