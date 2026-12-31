"""Finding a prop firm: search, keywords and rankings over the rulebook (app/rulebook.py).

Everything here is worked out from the rules on file, which carry the official page they were
read on. Nothing is rated by taste:

* a keyword is true for a plan only when its rules say so. A page that is silent leaves the
  keyword off; a rule marked unclear never turns one on;
* a ranking is one figure per plan with the reason beside it, and plans whose pages leave
  that figure open are not ranked (they are counted, so the gap is visible);
* what suits a player is a different question, answered from their trades by app/advice.py.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cached_property, lru_cache
from typing import Callable, Iterable, Optional, Sequence

from . import rulebook
from .rulebook import HUNDRED, MODES, Firm, Program, Size, Stage, _num, usd


class Plan:
    """One plan of a firm with its rules at hand."""

    def __init__(self, firm: Firm, program: Program, only: Optional[Size] = None):
        self.firm, self.program = firm, program
        self.sizes: tuple[Size, ...] = (only,) if only else tuple(program.sizes)  # the accounts looked at
        self.tests: tuple[Stage, ...] = program.tests or program.stages[:1]  # what stands before the first payout
        self.funded: Optional[Stage] = next((s for s in program.stages if s.funded), None)

    @property
    def key(self) -> str:
        return f"{self.firm.id}/{self.program.id}"

    @cached_property
    def small(self) -> Size:
        return min(self.sizes, key=lambda s: s.size)

    def rules(self, stage: Stage, size: Optional[Size] = None) -> dict[str, dict]:
        """The stage's rules for a size, by kind; the first of a kind counts."""
        return _rules(self.firm.id, self.program.id, stage.id, (size or self.small).index)

    def rule(self, kind: str, stage: Optional[Stage] = None, size: Optional[Size] = None) -> Optional[dict]:
        return self.rules(stage or self.tests[0], size).get(kind)

    def every(self, kind: str, stages: Optional[Sequence[Stage]] = None) -> list[Optional[dict]]:
        return [self.rules(stage).get(kind) for stage in (stages or self.program.stages)]

    @cached_property
    def fee(self) -> Optional[tuple[Decimal, Size]]:
        """The lowest printed price and the size it buys."""
        priced = [(s.fee, s) for s in self.sizes if s.fee is not None]
        return min(priced, key=lambda item: (item[0], -item[1].size)) if priced else None

    @cached_property
    def split(self) -> Optional[Decimal]:
        """The share of the profit a player keeps to begin with."""
        found = [r["split"] for s in self.program.stages for r in s.rules if r["k"] == "payout" and r.get("split")]
        return Decimal(str(found[0])) if found else None

    @cached_property
    def payout(self) -> str:
        return rulebook.payout_line(self.firm, self.program, self.small)

    @cached_property
    def paid_every(self) -> Optional[int]:
        """Days from one payout to the next; 0 is on demand or daily. None when the page does not say."""
        return payout_pace(self.payout)

    @cached_property
    def days_asked(self) -> int:
        """The most trading days any one test asks for. A page without such a rule asks for none."""
        return max((_days(self.rules(stage)) for stage in self.tests), default=0)


@lru_cache(maxsize=4096)
def _rules(firm_id: str, program_id: str, stage_id: str, index: int) -> dict[str, dict]:
    firm = rulebook.firms()[firm_id]
    program = firm.program(program_id)
    stage, size = program.stage(stage_id), program.sizes[index]
    out: dict[str, dict] = {}
    for rule in rulebook.rules_for(firm, program, stage, size):
        out.setdefault(rule["k"], rule)
    return out


@lru_cache(maxsize=1)
def plans() -> tuple[Plan, ...]:
    return tuple(Plan(firm, program) for firm in rulebook.firms().values() for program in firm.programs)


def _days(rules: dict[str, dict]) -> int:
    return max(int((rules.get(kind) or {}).get("n") or 0) for kind in ("min_days", "win_days", "time_min"))


_EVERY = re.compile(r"\bevery (\d+|two|three|five) (?:business )?(day|week)s?\b", re.I)
_NUMBER = {"two": 2, "three": 3, "five": 5}


def payout_pace(text: str) -> Optional[int]:
    """'Every 14 days.' -> 14, 'On demand' -> 0. The sentences are the rulebook's own (tests/test_finder.py)."""
    low = text.lower()
    if re.search(r"\bon demand\b|\bany day\b|\bany time\b|\bdaily\b|\bevery day\b|\bone a day\b", low):
        return 0
    found = _EVERY.search(low)
    if found:
        count = _NUMBER.get(found[1]) or int(found[1])
        return count * (7 if found[2] == "week" else 1)
    if re.search(r"\bevery week\b|\beach week\b|\bevery wednesday\b", low):
        return 7
    return 15 if "twice a month" in low else None


# ---------------------------------------------------------------------------
# Keywords
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Keyword:
    key: str
    label: str
    group: str
    about: str  # what has to be true, in one sentence
    true: Callable[[Plan], bool]
    said: tuple[str, ...] = ()  # other ways to type it


def _clear(rule: Optional[dict]) -> bool:
    return rule is not None and not rule.get("unclear")


def _allowed(kind: str) -> Callable[[Plan], bool]:
    """Allowed where a page speaks of it, forbidden nowhere, and said of the test (or of the only stage)."""
    def check(plan: Plan) -> bool:
        found = plan.every(kind)
        return (all(r is None or (_clear(r) and r.get("ok")) for r in found)
                and all(_clear(plan.rule(kind, stage)) for stage in plan.tests))
    return check


def _overnight(plan: Plan) -> bool:
    """Said outright, or because the weekend is allowed and no page forbids the night."""
    return _allowed("overnight")(plan) or (_allowed("weekend")(plan) and all(r is None or r.get("ok") for r in plan.every("overnight")))


def _never(*kinds: str) -> Callable[[Plan], bool]:
    return lambda plan: all(r is None for kind in kinds for r in plan.every(kind))


def _floor(*modes: str) -> Callable[[Plan], bool]:
    return lambda plan: all(r is not None and r.get("mode") in modes for r in plan.every("max_loss", plan.tests))


def _soft_daily(plan: Plan) -> bool:
    found = [r for r in plan.every("daily_loss") if r]
    return bool(found) and all(r.get("effect") == "pause" and not r.get("unclear") for r in found)


def _together(plan: Plan) -> Optional[Decimal]:
    """All the targets before the first payout, as a share of the account. None when one is not printed."""
    total = Decimal(0)
    for stage in plan.tests:
        rule = plan.rule("target", stage)
        if not _clear(rule) or not rule.get("amount"):
            return None
        total += Decimal(rule["amount"]) / plan.small.size * HUNDRED
    return total


def _room(plan: Plan, size: Optional[Size] = None) -> Optional[Decimal]:
    """The maximum loss of the first stage as a share of the account."""
    rule, size = plan.rule("max_loss", size=size), size or plan.small
    return Decimal(rule["amount"]) / size.size * HUNDRED if rule and rule.get("amount") else None


KEYWORDS: tuple[Keyword, ...] = (
    Keyword("one", "One step", "Test", "One test, then the funded account.", lambda p: p.program.shape == "One step",
            ("1 step", "one phase", "1 phase", "single step")),
    Keyword("two", "Two steps", "Test", "Two tests before the funded account.", lambda p: p.program.shape == "Two steps",
            ("2 step", "two step", "two phase", "2 phase")),
    Keyword("many", "Three steps or more", "Test", "Three tests or more, usually with smaller targets.",
            lambda p: len(p.program.tests) > 2, ("3 step", "three step", "three phase", "3 phase")),
    Keyword("instant", "No test", "Test", "Funded from the first day, without a test.", lambda p: not p.program.tests,
            ("instant funding", "instant", "straight to funded")),
    Keyword("target6", "Target 6% or less", "Test", "All targets before the funded account add up to 6% or less.",
            lambda p: bool(p.program.tests) and (_together(p) or HUNDRED) <= 6, ("small target", "low target", "easy target")),
    Keyword("anytime", "No time limit", "Time", "Its page says a test may take as long as it needs.",
            lambda p: all(_clear(r) and not r.get("n") for r in p.every("time_limit", p.tests)), ("no deadline", "unlimited time", "unlimited days")),
    Keyword("nodays", "No minimum days", "Time", "No test asks for a number of trading or winning days.",
            lambda p: p.days_asked == 0, ("no min days", "no minimum trading days", "no minimum number of days")),
    Keyword("days3", "3 days or fewer", "Time", "No test asks for more than three trading or winning days.",
            lambda p: p.days_asked <= 3, ("low minimum days", "low min days", "few days", "low minimum trading days")),
    Keyword("fixed", "Fixed floor", "Loss", "The maximum loss stays where it starts and never follows your profit.", _floor("static"),
            ("static drawdown", "fixed drawdown", "no trailing drawdown", "no trailing")),
    Keyword("eod", "Floor moves at day's end", "Loss", "The maximum loss follows your best end-of-day balance, not open profit.",
            _floor("eod"), ("end of day drawdown", "eod drawdown", "eod trailing", "eod")),
    Keyword("room10", "10% room or more", "Loss", "You may lose at least 10% of the account before it ends.",
            lambda p: _clear(p.rule("max_loss")) and (_room(p) or 0) >= 10, ("10% drawdown", "big drawdown", "large drawdown")),
    Keyword("nodaily", "No daily limit", "Loss", "No stage has a daily loss limit.", _never("daily_loss"),
            ("no daily loss", "no daily loss limit", "no daily drawdown")),
    Keyword("softdaily", "Daily limit only pauses", "Loss", "Reaching the daily limit stops the day, not the account.", _soft_daily,
            ("soft daily", "soft breach", "daily pause")),
    Keyword("news", "News allowed", "Freedom", "Trading the news is allowed, in the test and once funded.", _allowed("news"),
            ("news trading allowed", "news trading", "trade news")),
    Keyword("weekend", "Weekend holding", "Freedom", "Positions may stay open over the weekend.", _allowed("weekend"),
            ("weekend holding allowed", "hold over the weekend", "weekend allowed", "holding over weekend")),
    Keyword("overnight", "Overnight holding", "Freedom", "Positions may stay open overnight.", _overnight,
            ("overnight allowed", "hold overnight", "swing trading", "swing")),
    Keyword("nobest", "No best-day rule", "Freedom", "No limit on how much of the profit one day may bring, for passing or for payouts.",
            _never("consistency", "spread"), ("no consistency rules", "no consistency rule", "no consistency", "no best day rule")),
    Keyword("nostop", "No stop or trade-length rules", "Freedom",
            "No rule on stops, risk per trade or how long a trade must last.",
            _never("stop_loss", "trade_risk", "hold_time", "hold_average", "open_loss"), ("scalping allowed", "scalping", "no stop loss rule")),
    Keyword("fee50", "Under $50 to start", "Money", "Its cheapest account has a printed price below $50.",
            lambda p: p.fee is not None and p.fee[0] < 50, ("cheap", "low fee", "low fees", "lower fees")),
    Keyword("fee100", "Under $100 to start", "Money", "Its cheapest account has a printed price below $100.",
            lambda p: p.fee is not None and p.fee[0] < 100),
    Keyword("feeback", "Fee comes back", "Money", "The price is paid back once you are funded.",
            lambda p: "fee comes back" in p.payout.lower(), ("refundable fee", "fee refund", "refund")),
    Keyword("keep90", "You keep 90% or more", "Money", "The share of profit you keep from the first payout.",
            lambda p: (p.split or 0) >= 90, ("90% split", "high split", "90% profit split", "high profit split")),
    Keyword("fastpay", "Paid within a week", "Money", "Payouts on demand, daily or at most seven days apart.",
            lambda p: p.paid_every is not None and p.paid_every <= 7, ("fast payout", "fast payouts", "weekly payout", "daily payout", "on demand payout")),
)
GROUPS = tuple(dict.fromkeys(k.group for k in KEYWORDS))
BY_KEY = {k.key: k for k in KEYWORDS}


@lru_cache(maxsize=1)
def truths() -> dict[str, frozenset[str]]:
    """Each plan's keywords. The rulebook does not change while the server runs."""
    return {plan.key: frozenset(k.key for k in KEYWORDS if k.true(plan)) for plan in plans()}


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

ALSO = {  # what else people call a rule, added to its line
    "target": "profit target goal", "daily_loss": "daily drawdown loss limit", "consistency": "consistency rule best day",
    "spread": "consistency rule", "min_days": "minimum trading days", "win_days": "minimum winning profitable days",
    "time_limit": "time limit deadline", "news": "news trading", "weekend": "weekend holding swing",
    "overnight": "overnight holding swing", "hold_time": "scalping minimum trade duration", "hold_average": "scalping trade duration",
    "payout": "payout withdrawal profit split share", "fee": "price cost fee subscription", "lots": "contracts lots position size",
    "trade_risk": "risk per trade", "stop_loss": "stop loss mandatory", "conduct": "restrictions forbidden",
    "leverage": "leverage", "scaling": "scaling plan grow", "inactivity": "inactive inactivity",
}
MODE_WORDS = {
    "static": "static fixed drawdown", "eod": "trailing drawdown end of day eod", "live": "trailing drawdown intraday live",
    "closed": "trailing drawdown closed balance", None: "drawdown",
}
STOP = {"the", "a", "an", "with", "and", "or", "for", "of", "in", "to", "is", "are", "firm", "firms", "prop", "that", "allow", "allows"}


def tidy(text: str) -> str:
    """Lower case, '$50,000' and '50k' written one way, hyphens as spaces."""
    low = re.sub(r"(?<=\d),(?=\d)", "", text.lower()).replace("$", "").replace("−", "-")
    low = re.sub(r"[-/_]", " ", low)
    return " ".join(re.sub(r"[^\w.% ]", " ", low).split())


@dataclass(frozen=True)
class Asked:
    """What a typed search means: keywords it names, and the words left over."""
    keywords: tuple[str, ...]
    words: tuple[str, ...]


@lru_cache(maxsize=1)
def _phrases() -> list[tuple[str, str]]:
    found = [(tidy(said), k.key) for k in KEYWORDS for said in (k.label, *k.said)]
    return sorted(found, key=lambda item: -len(item[0]))


def asked(query: str) -> Asked:
    """'no time limit 50k' -> the keyword No time limit, and the word 50k."""
    text, keys = f" {tidy(query)} ", []
    for phrase, key in _phrases():
        found = re.search(rf" {re.escape(phrase)}s? ", text)
        if found:
            text = text[:found.start()] + " " + text[found.end() - 1:]
            keys.append(key)
    return Asked(tuple(dict.fromkeys(keys)), tuple(w for w in text.split() if w not in STOP))


@dataclass(frozen=True)
class Index:
    head: tuple[str, ...]  # words of the firm and the plan themselves
    lines: tuple[tuple[tuple[str, ...], str, str], ...]  # (words, the rule's name, its text)


@lru_cache(maxsize=1)
def index() -> dict[str, Index]:
    out = {}
    for plan in plans():
        firm, program = plan.firm, plan.program
        sizes = [f"{s.label} {rulebook.short_usd(s.size)} {s.size:f}" for s in program.sizes]
        head = tidy(" ".join([firm.name, firm.id, program.name, program.shape, *program.market_names, *sizes]))
        lines: dict[str, tuple] = {}
        for stage in program.stages:
            for size in program.sizes:
                for kind, rule in plan.rules(stage, size).items():
                    if rule["text"] and rule["text"] not in lines:
                        extra = MODE_WORDS.get(rule.get("mode"), "") + " maximum" if kind == "max_loss" else ALSO.get(kind, "")
                        lines[rule["text"]] = (tuple(tidy(f"{rule['name']} {rule['text']} {extra}").split()), rule["name"], rule["text"])
        for text in (program.about, firm.about, firm.note):
            if text and text not in lines:
                lines[text] = (tuple(tidy(text).split()), "About", text)
        if firm.closed_to:
            text = "Not open to " + ", ".join(firm.closed_to) + "."
            lines[text] = (tuple(tidy(text + " countries country restricted").split()), "Countries", text)
        out[plan.key] = Index(tuple(dict.fromkeys(head.split())), tuple(lines.values()))
    return out


def _in(word: str, words: Iterable[str]) -> bool:
    """A word matches where another begins with it; a figure only where it stands whole."""
    whole = word[0].isdigit()
    return any(w == word or (not whole and w.startswith(word)) for w in words)


def search(plan: Plan, words: Sequence[str]) -> Optional[list[tuple[str, str]]]:
    """None when a word is nowhere in this plan. Otherwise the rules that hold the words its name does not."""
    entry = index()[plan.key]
    left = [w for w in words if not _in(w, entry.head)]
    if not left:
        return []
    if all(w[0].isdigit() for w in left):  # an amount alone names an account size, not a limit that happens to equal it
        return None
    left += [w for w in words if w not in left and w.isdigit() and len(w) < 4]  # 'news 2 minutes' is not about a 2-step plan
    for held, name, text in entry.lines:
        if all(_in(w, held) for w in left):
            return [(name, text)]
    if any(w[0].isdigit() for w in left):  # a figure means something only beside its words
        return None
    found = []
    for word in left:
        line = next(((name, text) for held, name, text in entry.lines if _in(word, held)), None)
        if line is None:
            return None
        found.append(line)
    return list(dict.fromkeys(found))[:3]


# ---------------------------------------------------------------------------
# Rankings from the rules alone
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Place:
    """Where a plan stands: what it is sorted by, the figure to show and what it is made of."""
    order: tuple
    figure: str
    why: str
    size: Optional[Size] = None  # the account the figure is about, when it is one of them


@dataclass(frozen=True)
class Ranking:
    key: str
    name: str
    about: str  # one line under the name
    how: str  # exactly how it is worked out, and what it leaves out
    place: Callable[[Plan], Optional[Place]]


def _monthly(plan: Plan) -> str:
    said = " ".join(((plan.rule("fee") or {}).get("say") or "", plan.program.name, plan.firm.about)).lower()
    return " a month" if "subscription" in said or "evaluation is monthly" in said else ""


_LATER = re.compile(r"(?<!no )(?<!lower )activation fee|the rest once|further \$|(?<!no )launch fee", re.I)


def later_cost(plan: Plan) -> str:
    """The rulebook's own sentence about a second payment, when the first is not the whole price."""
    said = [r.get("say") or "" for s in plan.program.stages for r in s.rules if r["k"] in ("fee", "payout")]
    for text in (*said, plan.program.about, plan.firm.about):
        for sentence in re.split(r"(?<=[.;]) ", text):
            if _LATER.search(sentence):
                return sentence.strip().rstrip(";.") + "."
    return ""


def _cheap(plan: Plan) -> Optional[Place]:
    if plan.fee is None:
        return None
    fee, size = plan.fee
    more = later_cost(plan)
    return Place((fee, -size.size), usd(fee) + _monthly(plan), f"The {size.label} account, {plan.program.shape.lower()}." + (" " + more if more else ""), size)


def luck(plan: Plan) -> Optional[float]:
    """How often someone without any edge would reach every target before the floor: a fair coin-flip
    walk. A fixed floor gives room / (room + target). A floor that follows the best balance gives
    e^(-target/room), and once it stops moving it is a fixed one again."""
    chance = 1.0
    for stage in plan.program.tests:
        target, floor = plan.rule("target", stage), plan.rule("max_loss", stage)
        if not (_clear(target) and _clear(floor) and target.get("amount") and floor.get("amount") and floor.get("mode")):
            return None
        aim, room = float(target["amount"]), float(floor["amount"])
        if floor["mode"] == "static":
            chance *= room / (room + aim)
            continue
        lock = floor.get("lock")
        stops = room + float(lock) if lock not in (None, "target") else None  # the profit at which the floor stops moving
        if stops is None or aim <= stops:
            chance *= math.exp(-aim / room)
        else:  # it stops `room` below that profit: from there a fixed floor
            chance *= math.exp(-stops / room) * room / (room + aim - stops)
    return chance if plan.program.tests else None


FLOORS = {
    "static": "a fixed floor", "eod": "a floor that follows your best day's end", "live": "a floor that follows open profit",
    "closed": "a floor that follows your best balance",
}


def _count(days: int) -> str:
    return f"{days} day{'s' if days != 1 else ''}"


def _easy(plan: Plan) -> Optional[Place]:
    chance = luck(plan)
    if chance is None:
        return None
    parts = []
    for stage in plan.program.tests:
        target, floor = plan.rule("target", stage), plan.rule("max_loss", stage)
        parts.append(f"{_share(target, plan)} to make, {_share(floor, plan)} to lose, {FLOORS[floor['mode']]}")
    asks = f" At least {_count(plan.days_asked)}." if plan.days_asked else ""
    return Place((-round(chance, 4), plan.days_asked), f"{round(chance * 100)}% by luck", "; then ".join(parts) + "." + asks)


def _share(rule: dict, plan: Plan) -> str:
    return _num((Decimal(rule["amount"]) / plan.small.size * HUNDRED).quantize(Decimal("0.1"))) + "%"


FREEDOMS: tuple[tuple[str, str], ...] = (
    ("anytime", "no time limit"), ("nodays", "no minimum days"), ("nobest", "no best-day rule"), ("news", "news allowed"),
    ("weekend", "weekend holding"), ("overnight", "overnight holding"), ("nostop", "no stop or trade-length rules"), ("fixed", "a fixed floor"),
)


def _free(plan: Plan) -> Optional[Place]:
    true = truths()[plan.key]
    has = [name for key, name in FREEDOMS if key in true]
    daily = "nodaily" in true or "softdaily" in true
    if daily:
        has.append("no daily limit" if "nodaily" in true else "a daily limit that only pauses")
    count = len(has)
    if not count:
        return None
    text = ", ".join(has)
    return Place((-count,), f"{count} of {len(FREEDOMS) + 1}", text[:1].upper() + text[1:] + ".")


def _strict(plan: Plan) -> Optional[Place]:
    best = None
    for size in plan.sizes:
        rule = plan.rule("max_loss", size=size)
        room = _room(plan, size)
        if room is not None and _clear(rule) and (best is None or room < best[0]):
            best = (room, size, rule)
    if best is None:
        return None
    room, size, rule = best
    daily = plan.rule("daily_loss", size=size)
    day = Decimal(daily["amount"]) / size.size * HUNDRED if daily and daily.get("amount") else None
    moves = {"live": 0, "closed": 1, "eod": 2, "static": 3}.get(rule.get("mode"), 4)
    one = lambda v: _num(v.quantize(Decimal("0.1"))) + "%"
    why = f"{usd(rule['amount'])} on the {size.label} account, {MODES[rule.get('mode')]}"
    why += f"; {one(day)} in a day" if day is not None else "; no daily limit"
    return Place((round(room, 3), moves, day if day is not None else HUNDRED), f"{one(room)} of room", why + ".", size)


COMPARED = (("max_loss", "the maximum loss"), ("daily_loss", "the daily limit"), ("lots", "the position size"), ("news", "the news rule"),
            ("weekend", "the weekend rule"), ("overnight", "the overnight rule"), ("consistency", "the best-day rule"),
            ("hold_time", "the shortest trade"), ("trade_risk", "the risk per trade"), ("stop_loss", "the stop rule"))
SILENT = {"news", "weekend", "overnight", "lots"}  # a page that names these for one stage only may just not repeat them


def _real(plan: Plan) -> Optional[Place]:
    if not plan.program.tests or plan.funded is None:
        return None
    test, live = plan.rules(plan.program.tests[-1]), plan.rules(plan.funded)
    if not (test.get("max_loss") and live.get("max_loss")) or test["max_loss"].get("unclear") or live["max_loss"].get("unclear"):
        return None
    differ, same = [], 0
    for kind, name in COMPARED:
        a, b = test.get(kind), live.get(kind)
        if a is None and b is None or (kind in SILENT and (a is None or b is None)):
            continue
        fields = ("amount", "mode", "ok", "pct", "n") if kind != "max_loss" else ("amount", "mode")
        if a is None or b is None or any(a.get(f) != b.get(f) for f in fields):
            differ.append(name)
        else:
            same += 1
    figure = "Same rules" if not differ else f"{len(differ)} change{'s' if len(differ) != 1 else ''}"
    why = (f"All {same} limits its pages give for both are the same." if not differ
           else "Once funded, " + _and(differ) + (" changes." if len(differ) == 1 else " change."))
    return Place((len(differ), -same), figure, why)


def _and(words: Sequence[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _pay(plan: Plan) -> Optional[Place]:
    if plan.split is None:
        return None
    pace = plan.paid_every
    when = "" if pace is None else ", on demand" if pace == 0 else f", every {pace} days"
    return Place((-plan.split, pace if pace is not None else 99), f"{_num(plan.split)}%{when}", plan.payout)


def _value(plan: Plan) -> Optional[Place]:
    if later_cost(plan):  # the printed price is only the first part of it
        return None
    best = None
    for size in plan.sizes:
        rule = plan.rule("max_loss", size=size)
        if size.fee and _clear(rule) and rule.get("amount"):
            worth = Decimal(rule["amount"]) / size.fee
            if best is None or worth > best[0]:
                best = (worth, size, rule["amount"])
    if best is None:
        return None
    worth, size, room = best
    return Place((-round(worth, 2),), f"${_num(worth.quantize(Decimal(1)))} per $1", f"{usd(room)} of room for {usd(size.fee)}{_monthly(plan)}, {size.label}.", size)


def _quick(plan: Plan) -> Optional[Place]:
    if not plan.program.tests:
        return None
    asked_ = [_days(plan.rules(stage)) for stage in plan.program.tests]
    total = sum(asked_)
    chance = luck(plan) or 0
    text = "No test asks for a number of days." if not total else f"{' + '.join(map(str, asked_))} days over {len(asked_)} tests." if len(asked_) > 1 else f"One test of at least {_count(total)}."
    return Place((total, len(asked_), -round(chance, 4)), _count(total), text)


RANKINGS: tuple[Ranking, ...] = (
    Ranking("cheap", "Lowest entry cost", "The smallest printed price",
            "The lowest price on the firm's own page, for whichever size it buys. Discounts are not counted, and a monthly price is named as one.", _cheap),
    Ranking("easy", "Easiest requirements", "Targets against the room to lose",
            "How often someone with no edge at all would pass: a coin-flip account has to reach every target before it touches the floor. "
            "It shows how much a test asks, not your chances. Daily limits, days and best-day rules are not in it.", _easy),
    Ranking("free", "Most flexible rules", "Freedoms its pages state",
            "One point for each: " + ", ".join(name for _, name in FREEDOMS) + ", and no daily limit or one that only pauses. A page that says nothing scores nothing.", _free),
    Ranking("real", "Most realistic test", "Same rules once funded",
            "How many limits change between the last test and the funded account. The fewer, the more passing says about what comes after.", _real),
    Ranking("strict", "Strictest risk limits", "The least room to lose",
            "The maximum loss as a share of the account, at the size where it is smallest. A floor that follows open profit goes before one that stays.", _strict),
    Ranking("pay", "Best payout terms", "Share you keep, then how soon",
            "The share of profit you keep from the first payout, then the days between payouts. Caps and buffers are in the sentence beside it.", _pay),
    Ranking("value", "Most room for the price", "Maximum loss per dollar paid",
            "The maximum loss divided by the printed price, at the size where that is best. What you can be down before it ends, for each dollar paid. Plans with a second payment later are left out.", _value),
    Ranking("quick", "Fewest days to pass", "Trading days the tests ask for",
            "The trading or winning days every test asks for, added up. Fewer tests go first, then the easier targets.", _quick),
)
RANKED = {r.key: r for r in RANKINGS}


@lru_cache(maxsize=128)
def ranked(key: str, size: Optional[Decimal] = None) -> tuple[tuple[Plan, Place], ...]:
    """Every plan this ranking can place, best first; for one account size when one is chosen. Only firms that are open."""
    ranking = RANKED[key]
    looked = plans() if size is None else [Plan(p.firm, p.program, only) for p in plans() if (only := p.program.size_of(size))]
    rows = [(plan, place) for plan in looked if plan.firm.status == "open" and (place := ranking.place(plan))]
    return tuple(sorted(rows, key=lambda row: (row[1].order, row[0].firm.name.lower(), row[0].program.name)))


def left_out(key: str) -> int:
    """How many open plans a ranking cannot place, because a page leaves the figure open."""
    return sum(1 for p in plans() if p.firm.status == "open") - len(ranked(key))


def leaders(key: str, count: int = 3) -> list[tuple[Plan, Place]]:
    """The first plans of a ranking, one per firm."""
    out: dict[str, tuple[Plan, Place]] = {}
    for plan, place in ranked(key):
        out.setdefault(plan.firm.id, (plan, place))
        if len(out) == count:
            break
    return list(out.values())


# ---------------------------------------------------------------------------
# Putting it together
# ---------------------------------------------------------------------------

@dataclass
class Wanted:
    """Everything chosen on the page."""
    q: str = ""
    market: str = ""
    size: Optional[Decimal] = None
    budget: Optional[Decimal] = None
    keys: tuple[str, ...] = ()
    asked: Asked = field(default_factory=lambda: Asked((), ()))

    @property
    def all_keys(self) -> frozenset[str]:
        return frozenset(self.keys) | frozenset(self.asked.keywords)

    @property
    def any(self) -> bool:
        return bool(self.q.strip() or self.market or self.size or self.budget or self.keys)

    def size_in(self, plan: Plan) -> Optional[Size]:
        return plan.program.size_of(self.size) if self.size else None

    def takes(self, plan: Plan, keys: Optional[frozenset[str]] = None) -> bool:
        """The choices without the search words."""
        size = self.size_in(plan)
        if self.market and self.market not in plan.program.markets or self.size and size is None:
            return False
        if self.budget is not None:
            fee = size.fee if size else plan.fee[0] if plan.fee else None
            if fee is None or fee > self.budget:
                return False
        return (self.all_keys if keys is None else keys) <= truths()[plan.key]


def wanted(q: str = "", market: str = "", size: str = "", budget: str = "", keys: Sequence[str] = ()) -> Wanted:
    """The page's own choices, cleaned: anything unknown is left out."""
    def amount(text: str) -> Optional[Decimal]:
        return Decimal(text) if text.isdigit() and 0 < len(text) < 9 else None
    q = q[:80]
    return Wanted(q, market if market in rulebook.MARKETS else "", amount(size), amount(budget),
                  tuple(dict.fromkeys(k for k in keys if k in BY_KEY)), asked(q))


def matches(want: Wanted) -> dict[str, list[tuple[str, str]]]:
    """The plans that fit everything chosen -> the rules a search word was found in."""
    out = {}
    for plan in plans():
        if want.takes(plan):
            found = search(plan, want.asked.words)
            if found is not None:
                out[plan.key] = found
    return out


def counts(want: Wanted) -> dict[str, int]:
    """For each keyword, how many firms are left once it is pressed too."""
    held = {plan.key for plan in plans() if search(plan, want.asked.words) is not None}
    left = [(plan.firm.id, truths()[plan.key]) for plan in plans() if plan.key in held and want.takes(plan)]
    return {k.key: len({firm for firm, true in left if k.key in true}) for k in KEYWORDS}


def sizes() -> list[Decimal]:
    """The account sizes at least ten firms sell, smallest first."""
    sold: dict[Decimal, set[str]] = {}
    for plan in plans():
        for size in plan.program.sizes:
            sold.setdefault(size.size, set()).add(plan.firm.id)
    return sorted(size for size, who in sold.items() if len(who) >= 10)


BUDGETS = (25, 50, 100, 200, 500)
