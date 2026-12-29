"""The prop firms' own rules, as data.

One JSON file per firm in app/firms/, each rule with the official page it was read on,
the day it was read and whether the page was clear about it. This module loads them,
turns a rule into plain words and works out its amounts for one account size. It holds
no opinion on trades: app/challenge.py checks trades against what comes out of here.

A rule is confirmed unless it carries `unclear`, which says what the page leaves open.
Nothing is filled in: an amount the page does not give stays None, and a challenge
with such a rule can never be called passed.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

FOLDER = Path(__file__).parent / "firms"
HUNDRED = Decimal(100)
MINUS = "−"

MARKETS = {
    "futures": "Futures", "forex": "Forex", "crypto": "Crypto", "stocks": "Stocks",
    "indices": "Index CFDs", "metals": "Metals",
}
STATUSES = {"open": "Open", "closed": "Closed", "unclear": "Not certain"}

# kind -> (name, group). The group decides where a rule stands on a page and in the checks.
KINDS: dict[str, tuple[str, str]] = {
    "target": ("Profit target", "goal"),
    "max_loss": ("Maximum loss", "limit"),
    "daily_loss": ("Daily loss", "limit"),
    "consistency": ("Best day", "goal"),
    "spread": ("Best days together", "goal"),
    "min_days": ("Trading days", "goal"),
    "win_days": ("Winning days", "goal"),
    "min_trades": ("Number of trades", "goal"),
    "time_min": ("Shortest time", "goal"),
    "score": ("The firm's own score", "goal"),
    "time_limit": ("Time limit", "limit"),
    "lots": ("Position size", "limit"),
    "open_loss": ("Open loss", "limit"),
    "trade_risk": ("Risk per trade", "limit"),
    "stop_loss": ("Stop on every trade", "limit"),
    "hold_time": ("Shortest trade", "limit"),
    "hold_average": ("Average trade length", "limit"),
    "overnight": ("Overnight", "limit"),
    "weekend": ("Weekend", "limit"),
    "news": ("News", "limit"),
    "news_share": ("Profit around news", "limit"),
    "inactivity": ("Inactivity", "limit"),
    "activity": ("Staying active", "limit"),
    "conduct": ("Not allowed", "conduct"),
    "scaling": ("Scaling", "info"),
    "leverage": ("Leverage", "info"),
    "day_cap": ("Profit cap per day", "info"),
    "fee": ("Fee", "info"),
    "payout": ("Payout", "info"),
}
ORDER = {kind: index for index, kind in enumerate(KINDS)}
MODES = {
    "static": "fixed", "eod": "end of day", "live": "live", "closed": "closed balance", None: "not stated",
}


def usd(value: Any) -> str:
    """'$3,000', '$66.67', '−$250'. No cents when there are none."""
    amount = Decimal(value).quantize(Decimal("0.01"))
    text = f"{abs(amount):,.2f}"
    return (MINUS if amount < 0 else "") + "$" + (text[:-3] if text.endswith(".00") else text)


def short_usd(value: Any) -> str:
    """An account size: '$50K', '$2.5K', '$1M'."""
    amount = Decimal(value)
    for unit, letter in ((Decimal(1_000_000), "M"), (Decimal(1000), "K")):
        if amount >= unit:
            return f"${format((amount / unit).normalize(), 'f')}{letter}"
    return usd(amount)


def _num(value: Any) -> str:
    return format(Decimal(str(value)).normalize(), "f")


@dataclass(frozen=True)
class Source:
    key: str
    url: str
    title: str
    read: date
    seen: tuple[str, ...] = ()


@dataclass(frozen=True)
class Size:
    index: int
    size: Decimal
    row: dict

    @property
    def label(self) -> str:
        return short_usd(self.size)

    @property
    def fee(self) -> Optional[Decimal]:
        return None if self.row.get("fee") is None else Decimal(str(self.row["fee"]))


@dataclass(frozen=True)
class Stage:
    id: str
    name: str
    funded: bool
    zero: bool  # the balance shown starts at nothing, not at the account size
    rules: tuple[dict, ...]
    src: str


@dataclass(frozen=True)
class Program:
    id: str
    name: str
    about: str
    sizes: tuple[Size, ...]
    stages: tuple[Stage, ...]
    clock: dict
    src: str
    firm_id: str = ""
    markets: tuple[str, ...] = ()  # a firm with futures and CFD accounts sells them as separate plans

    @property
    def market_names(self) -> list[str]:
        return [MARKETS[m] for m in self.markets]

    @property
    def tests(self) -> tuple[Stage, ...]:
        return tuple(stage for stage in self.stages if not stage.funded)

    @property
    def first(self) -> Stage:
        return self.stages[0]

    @property
    def shape(self) -> str:
        """'One step', 'Two steps', 'Instant'."""
        count = len(self.tests)
        return {0: "Instant", 1: "One step", 2: "Two steps", 3: "Three steps"}.get(count, f"{count} steps")

    def size_near(self, amount: Decimal) -> Size:
        return min(self.sizes, key=lambda s: (abs(s.size - amount), s.size))

    def size_of(self, amount: Any) -> Optional[Size]:
        wanted = Decimal(str(amount))
        return next((s for s in self.sizes if s.size == wanted), None)

    def stage(self, stage_id: str) -> Optional[Stage]:
        return next((s for s in self.stages if s.id == stage_id), None)

    def after(self, stage_id: str) -> Optional[Stage]:
        ids = [s.id for s in self.stages]
        place = ids.index(stage_id) + 1 if stage_id in ids else len(ids)
        return self.stages[place] if place < len(ids) else None


@dataclass(frozen=True)
class Firm:
    id: str
    name: str
    site: str
    status: str
    markets: tuple[str, ...]
    clock: dict
    about: str
    note: str
    closed_to: tuple[str, ...]
    sources: dict[str, Source]
    programs: tuple[Program, ...]
    changes: tuple[dict, ...] = field(default=())
    researched: Optional[date] = None  # the day its rules were first written down

    @property
    def read(self) -> date:
        """The day its rules were last checked against the official pages: the oldest page counts."""
        return min(source.read for source in self.sources.values())

    @property
    def market_names(self) -> list[str]:
        return [MARKETS[m] for m in self.markets]

    @property
    def shapes(self) -> list[str]:
        return list(dict.fromkeys(program.shape for program in self.programs))

    @property
    def unclear_count(self) -> int:
        return sum(1 for p in self.programs for s in p.stages for r in s.rules if r.get("unclear"))

    def program(self, program_id: str) -> Optional[Program]:
        return next((p for p in self.programs if p.id == program_id), None)


@dataclass(frozen=True)
class Listed:
    """A firm this app knows by name only, and why its rules are not here."""
    name: str
    site: str
    markets: tuple[str, ...]
    status: str
    why: str


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _firm(raw: dict) -> Firm:
    sources = {
        key: Source(key, s["url"], s["title"], date.fromisoformat(s["read"]), tuple(s.get("seen", ())))
        for key, s in raw["sources"].items()
    }
    programs = []
    for p in raw["programs"]:
        sizes = tuple(Size(i, Decimal(str(row["size"])), row) for i, row in enumerate(p["sizes"]))
        stages = []
        for s in p["stages"]:
            src = s.get("src") or p["src"]
            rules = tuple({**rule, "src": rule.get("src") or src} for rule in s["rules"])
            stages.append(Stage(
                s["id"], s["name"], bool(s.get("funded")), bool(s.get("zero")),
                tuple(sorted(rules, key=lambda r: ORDER[r["k"]])), src,
            ))
        programs.append(Program(
            p["id"], p["name"], p.get("about", ""), sizes, tuple(stages), p.get("clock") or raw["clock"],
            p["src"], raw["id"], tuple(p.get("markets") or raw["markets"]),
        ))
    return Firm(
        raw["id"], raw["name"], raw["site"], raw["status"], tuple(raw["markets"]), raw["clock"],
        raw.get("about", ""), raw.get("note", ""), tuple((raw.get("closed_to") or {}).get("countries", ())),
        sources, tuple(programs), tuple(raw.get("changes", ())), date.fromisoformat(raw["researched"]),
    )


@lru_cache(maxsize=1)
def firms() -> dict[str, Firm]:
    """Every firm with rules on file, by id, in name order."""
    found = []
    for path in FOLDER.glob("*.json"):
        if path.name.startswith("_"):
            continue
        found.append(_firm(json.loads(path.read_text(encoding="utf-8"))))
    return {firm.id: firm for firm in sorted(found, key=lambda f: f.name.lower())}


@lru_cache(maxsize=1)
def listed() -> list[Listed]:
    """Firms known by name only: closed, or their official pages could not be read."""
    raw = json.loads((FOLDER / "_listed.json").read_text(encoding="utf-8"))
    return sorted(
        (Listed(r["name"], r.get("site", ""), tuple(r.get("markets", ())), r["status"], r["why"]) for r in raw),
        key=lambda f: f.name.lower(),
    )


@lru_cache(maxsize=1)
def version() -> str:
    """Changes whenever any rule on file does, so answers worked out from older rules are redone."""
    digest = hashlib.sha256()
    for path in sorted(FOLDER.glob("*.json")):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def firm(firm_id: Optional[str]) -> Optional[Firm]:
    return firms().get(firm_id or "")


# ---------------------------------------------------------------------------
# One rule for one account size
# ---------------------------------------------------------------------------

AMOUNTS = ("target", "max_loss", "daily_loss", "open_loss", "trade_risk", "day_cap")
SIZED = AMOUNTS + ("lots",)


def _pick(value: Any, size: Size, count: int) -> Any:
    """A list lines up with the program's sizes; anything else counts for all of them."""
    return value[size.index] if isinstance(value, list) and len(value) == count else value


def resolve(rule: dict, size: Size, program: Program, stage: Stage, sources: dict[str, Source]) -> dict:
    """The rule with its amounts for this size, its wording and its source. Safe to store as JSON."""
    count = len(program.sizes)
    kind = rule["k"]
    out = {key: _pick(value, size, count) for key, value in rule.items() if key != "src"}
    if kind in AMOUNTS:
        amount = out.pop("by", None)
        if amount is None and out.get("pct") is not None:
            amount = Decimal(str(out["pct"])) * size.size / HUNDRED
        if amount is None and stage.funded and kind == "daily_loss":
            amount = size.row.get("funded_daily")
        if amount is None:
            amount = size.row.get(kind)
        out["amount"] = None if amount is None else _num(amount)
    elif kind == "lots":
        amount = out.pop("by", None)
        if amount is None and stage.funded:
            amount = size.row.get("funded_lots")
        if amount is None:
            amount = size.row.get("lots")
        out["amount"] = None if amount is None else _num(amount)
    elif kind == "win_days":
        if out.get("min_pct") is not None:
            out["min_profit"] = _num(Decimal(str(out["min_pct"])) * size.size / HUNDRED)
        elif out.get("min_profit") is not None:
            out["min_profit"] = _num(out["min_profit"])
    out["name"], out["group"] = KINDS[kind]
    out["text"] = describe(out, size.size)
    source = sources.get(rule["src"])
    if source:
        out["url"], out["page"], out["read"] = source.url, source.title, source.read.isoformat()
    return out


def rules_for(owner: Firm, program: Program, stage: Stage, size: Size) -> list[dict]:
    """The stage's rules for this size. An amount left out without a reason means the page has no
    such rule for this size (many 25K accounts have no daily limit), so the rule is not listed."""
    done = [resolve(rule, size, program, stage, owner.sources) for rule in stage.rules]
    return [r for r in done if r["k"] not in SIZED or r["amount"] is not None or r.get("unclear")]


def _share(amount: Any, size: Decimal) -> str:
    share = Decimal(amount) / size * HUNDRED
    return f"{_num(share.quantize(Decimal('0.01')))}%"


def _per(rule: dict, size: Decimal) -> str:
    return f"{usd(rule['amount'])} ({_share(rule['amount'], size)})"


def _seconds(count: int) -> str:
    return f"{count // 60} minutes" if count >= 120 and count % 60 == 0 else "a minute" if count == 60 else f"{count} seconds"


def _lock(rule: dict) -> str:
    lock = rule.get("lock")
    if lock is None:
        return ""
    if lock == "target":
        return " It stops moving once the target is reached."
    lock = Decimal(str(lock))
    if lock == 0:
        return " It stops moving at the starting balance."
    return f" It stops moving at {usd(lock)} above the starting balance."


def describe(rule: dict, size: Decimal) -> str:
    """One rule in plain words, for this size. Written from its figures, so the two cannot differ."""
    kind, amount, n = rule["k"], rule.get("amount"), rule.get("n")
    say = rule.get("say")
    if kind == "target":
        return f"Make {_per(rule, size)}." if amount else "A profit target the official pages do not print."
    if kind == "max_loss":
        if not amount:
            return "A maximum loss whose amount the official pages do not print."
        much = _per(rule, size)
        if rule.get("mode") == "static":
            return f"Never fall {much} below the starting balance."
        if rule.get("mode") == "eod":
            return f"Never fall {much} below your best end-of-day balance.{_lock(rule)}"
        if rule.get("mode") == "live":
            return f"Never fall {much} below the highest point of the account, open profit included.{_lock(rule)}"
        if rule.get("mode") == "closed":
            return f"Never fall {much} below your highest closed balance.{_lock(rule)}"
        return f"Never lose more than {much}."
    if kind == "daily_loss":
        effect = "Reaching it stops trading for the day." if rule.get("effect") == "pause" else "Reaching it ends the account."
        if not amount:
            return "A daily loss limit whose amount the official pages do not print. " + effect
        base = {
            "higher": " Counted from the higher of balance and equity at the start of the day.",
            "equity": " Counted from the equity at the end of the day before.",
            "balance": " Counted from the balance at the start of the day.",
            "initial": " A share of the starting balance, the same every day.",
        }.get(rule.get("base"), "")
        return f"Lose less than {_per(rule, size)} in a day. {effect}{base}"
    if kind == "consistency":
        pct = _num(rule["pct"])
        if rule.get("of") == "target":
            return f"Your best day may be at most {pct}% of the profit target. A bigger day raises the target."
        if rule.get("effect") == "payout":
            return f"For a payout, your best day may be at most {pct}% of the profit."
        return f"Your best day may be at most {pct}% of the profit. Over that, keep trading until it is."
    if kind == "spread":
        return f"Your next {rule['days']} best days together must reach {_num(rule['pct'])}% of the best one."
    if kind == "min_days":
        return "No minimum number of days." if not n else f"Trade on at least {n} day{'s' if n != 1 else ''}."
    if kind == "win_days":
        least = rule.get("min_profit")
        of = f" of {usd(least)} or more" if least and Decimal(least) > 0 else ""
        return f"At least {n} winning day{'s' if n != 1 else ''}{of}."
    if kind == "min_trades":
        return f"Make at least {n} trades."
    if kind == "time_min":
        return f"Stay in the stage for at least {n} days."
    if kind == "score":
        return say or "A score the firm works out itself."
    if kind == "time_limit":
        return f"{n} calendar days to finish." if n else "No time limit."
    if kind == "lots":
        if amount is None:
            return "A position limit the page does not give for this size."
        most = rule.get("micro_max")
        if most:
            return f"At most {amount} minis or {most} micros at once."
        micro = rule.get("micro")
        one = "" if Decimal(amount) == 1 else "s"
        return (f"At most {amount} mini{one} at once; {micro} micros count as one." if micro
                else f"At most {amount} lot{one} at once.")
    if kind == "open_loss":
        effect = "It is a warning first." if rule.get("effect") == "warn" else "Passing it ends the account."
        return f"Open trades together may not be down more than {_per(rule, size)}. {effect}"
    if kind == "trade_risk":
        return f"Risk at most {_per(rule, size)} on one idea."
    if kind == "stop_loss":
        return f"Set a stop within {_seconds(n)} of opening."
    if kind == "hold_time":
        return f"Hold each trade for at least {_seconds(n)}."
    if kind == "hold_average":
        return f"Your trades must last {_seconds(n)} on average."
    if kind == "overnight":
        return "Positions may stay open overnight." if rule.get("ok") else "Be flat before the day closes."
    if kind == "weekend":
        return "Positions may stay open over the weekend." if rule.get("ok") else "Be flat before the weekend."
    if kind == "news":
        if rule.get("ok"):
            return "Trading the news is allowed."
        minutes = rule.get("minutes")
        return (f"No opening or closing within {minutes} minutes of listed news." if minutes
                else "No trading at listed news.")
    if kind == "inactivity":
        return f"Trade at least once every {n} days."
    if kind == "activity":
        return f"Trade regularly: at least once every {n} days."
    if kind == "day_cap":
        return f"At most {_per(rule, size)} of profit counts per day." if amount else (say or "")
    if kind == "payout":
        split = rule.get("split")
        head = f"You keep {_num(split)}%." if split else ""
        return " ".join(part for part in (head, say or "") if part)
    return say or ""


def facts(rules: list[dict], size: Size) -> dict[str, str]:
    """The few figures a summary shows, in the words of a table cell. Missing means the page has no such rule."""
    found: dict[str, dict] = {}
    for rule in rules:
        found.setdefault(rule["k"], rule)
    out: dict[str, str] = {}

    def amount(kind: str) -> Optional[str]:
        rule = found.get(kind)
        if not rule:
            return None
        return usd(rule["amount"]) if rule.get("amount") else "Not printed"

    out["target"] = amount("target") or "No target"
    loss = found.get("max_loss")
    out["max_loss"] = amount("max_loss") or "Not given"
    out["max_mode"] = MODES[loss.get("mode")] if loss else ""
    daily = found.get("daily_loss")
    out["daily_loss"] = amount("daily_loss") or "No limit"
    out["daily_effect"] = "" if not daily else "stops the day" if daily.get("effect") == "pause" else "ends the account"
    days = found.get("win_days")
    out["days"] = (
        f"{days['n']} winning" if days else str(found["min_days"]["n"]) if found.get("min_days") and found["min_days"].get("n")
        else "No minimum"
    )
    best = found.get("consistency")
    out["best_day"] = f"{_num(best['pct'])}% of {best.get('of', 'profit')}" if best else "No rule"
    lots = found.get("lots")
    out["lots"] = f"{lots['amount']} minis" if lots and lots.get("amount") and lots.get("micro") else (
        f"{lots['amount']} lots" if lots and lots.get("amount") else "Not given")
    for kind, yes, no in (("overnight", "Allowed", "Not allowed"), ("weekend", "Allowed", "Not allowed"),
                          ("news", "Allowed", "Restricted")):
        rule = found.get(kind)
        out[kind] = "Not stated" if rule is None else yes if rule.get("ok") else no
    limit = found.get("time_limit")
    out["time"] = "Not stated" if limit is None else f"{limit['n']} days" if limit.get("n") else "No limit"
    out["fee"] = usd(size.fee) if size.fee is not None else "See its site"
    return out


def payout_line(owner: Firm, program: Program, size: Size) -> str:
    """What the firm says about paying out, from its funded stage."""
    for stage in reversed(program.stages):
        for rule in rules_for(owner, program, stage, size):
            if rule["k"] == "payout" and rule["text"]:
                return rule["text"]
    return ""


# ---------------------------------------------------------------------------
# The trading day
# ---------------------------------------------------------------------------

def clock_of(raw: dict) -> dict:
    """A clock as stored: zone, when its day starts and, for day-trading firms, when it must be flat."""
    return {
        "tz": raw["tz"], "start": raw["start"], "flat_by": raw.get("flat_by"), "unclear": raw.get("unclear"),
    }


def clock_text(raw: dict) -> str:
    place = raw["tz"].split("/")[-1].replace("_", " ")
    if raw["tz"].startswith("Etc/"):
        place = "UTC" if raw["tz"] == "Etc/UTC" else "UTC" + raw["tz"][7:].replace("-", "#").replace("+", MINUS).replace("#", "+")
    text = f"The trading day starts at {raw['start']} {place} time."
    if raw.get("flat_by"):
        text += f" Positions close by {raw['flat_by']}."
    return text


# ---------------------------------------------------------------------------
# News dates
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Release:
    at: datetime  # New York time, naive
    name: str


@lru_cache(maxsize=1)
def releases() -> tuple[list[Release], dict]:
    """The large US releases with their official times, and where they were read.

    Enough to find a trade made right on the jobs report or a Fed decision. It is not a
    firm's own list, which can hold more: outside these dates a news rule stays open.
    """
    raw = json.loads((FOLDER / "_calendar.json").read_text(encoding="utf-8"))
    return [Release(datetime.fromisoformat(at), name) for at, name in raw["events"]], raw


def releases_between(start: datetime, end: datetime, zone: str) -> list[tuple[datetime, str]]:
    """Releases between two chart times, as chart times of that zone."""
    chart, new_york = ZoneInfo(zone), ZoneInfo("America/New_York")
    out = []
    for release in releases()[0]:
        local = release.at.replace(tzinfo=new_york).astimezone(chart).replace(tzinfo=None)
        if start <= local <= end:
            out.append((local, release.name))
    return out


def parse_time(text: str) -> time:
    return time.fromisoformat(text)


# ---------------------------------------------------------------------------
# Casual mode: rules a player sets
# ---------------------------------------------------------------------------

CASUAL = {
    "easy": {
        "name": "Easy", "about": "A small target and a lot of room. Good for a first try.",
        "target": 4, "max_loss": 10, "daily_loss": None, "min_days": 3, "best_day": None,
    },
    "steady": {
        "name": "Steady", "about": "Like a real test, with twice the room to be wrong.",
        "target": 6, "max_loss": 8, "daily_loss": 4, "min_days": 5, "best_day": None,
    },
    "own": {
        "name": "My own rules", "about": "Set every figure yourself.",
        "target": 5, "max_loss": 8, "daily_loss": 4, "min_days": 5, "best_day": 60,
    },
}
CASUAL_CLOCK = {"tz": "chart", "start": "00:00", "flat_by": None, "unclear": None}


def casual_rules(size: Decimal, target: Decimal, max_loss: Decimal, daily_loss: Optional[Decimal],
                 min_days: int, best_day: Optional[Decimal]) -> list[dict]:
    """Rules a player chose, in the same shape as a firm's, so one engine checks both.

    A daily loss only stops the day and the floor never moves: casual means a bad day
    is not the end.
    """
    rules: list[dict] = [
        {"k": "target", "pct": _num(target), "amount": _num(size * target / HUNDRED)},
        {"k": "max_loss", "mode": "static", "pct": _num(max_loss), "amount": _num(size * max_loss / HUNDRED)},
    ]
    if daily_loss:
        rules.append({"k": "daily_loss", "effect": "pause", "pct": _num(daily_loss),
                      "amount": _num(size * daily_loss / HUNDRED)})
    if best_day:
        rules.append({"k": "consistency", "pct": _num(best_day), "of": "profit", "effect": "more"})
    if min_days:
        rules.append({"k": "min_days", "n": min_days})
    for rule in rules:
        rule["name"], rule["group"] = KINDS[rule["k"]]
        rule["text"] = describe(rule, size)
    return rules
