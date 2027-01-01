"""The board: a page of widgets each player puts together (the Desk, in the LARP style).

This file knows what widgets there are, what each can be asked to show, and how a board is
changed. It draws nothing and reads no trades: the figures come from app/desk.py, the terminal
versions from app/terminal.py, the look from templates/_desk.html, the routes from app/desk_pages.py. A board is one row per player (`boards`),
so it is the same on their phone and their computer. What is stored is read forgivingly: a widget
or a choice this version does not know is left out, never an error.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, Optional, Sequence

from sqlalchemy.orm import Session

from .models import Board, utcnow

MOST = 24  # widgets on one board
SIZES = {"s": "Small", "m": "Medium", "l": "Large"}
LOOKS = {"panel": "Panel", "term": "Terminal"}
GROUPS = ("Your trading", "The battle", "Risk", "Market", "Tools", "System")


class BoardError(ValueError):
    """What was asked cannot be done. The message is for the player."""


@dataclass(frozen=True)
class Option:
    """One thing a widget can be asked. `choices` makes it a pick, otherwise it is typed."""
    key: str
    label: str
    start: str
    choices: tuple[tuple[str, str], ...] = ()
    low: str = ""  # a number, then: from low to high
    high: str = ""
    most: int = 0  # text, then: at most this many characters
    lines: bool = False
    caps: bool = False

    def read(self, value: Any) -> str:
        """The value as it is kept. Raises BoardError when it is not one."""
        value = str(value if value is not None else "").strip()
        if self.choices:
            if value not in dict(self.choices):
                raise BoardError(f"{self.label}: pick one of the choices.")
            return value
        if self.low:
            try:
                number = Decimal(value.replace(",", ".").rstrip("%"))
            except InvalidOperation:
                raise BoardError(f"{self.label} is a number.") from None
            if not number.is_finite() or not Decimal(self.low) <= number <= Decimal(self.high):
                raise BoardError(f"{self.label} goes from {self.low} to {self.high}.")
            return f"{number.normalize():f}"
        if not self.lines:
            value = " ".join(value.split())
        value = "".join(c for c in value if c == "\n" or c.isprintable())
        return (value.upper() if self.caps else value)[:self.most]


def _pick(key: str, label: str, start: str, **choices: str) -> Option:
    return Option(key, label, start, tuple((name.lstrip("_"), words) for name, words in choices.items()))


ROWS = _pick("rows", "Rows", "12", _6="6", _12="12", _24="24", _48="48")
SYMBOL = Option("symbol", "Only this symbol", "", most=12, caps=True)
NAME = Option("name", "Its name", "", most=32)
EVERY = _pick("every", "Refresh itself", "0", _0="When opened", _30="30 s", _60="1 min", _300="5 min")


@dataclass(frozen=True)
class Kind:
    key: str
    title: str
    about: str
    group: str
    size: str = "m"
    sizes: tuple[str, ...] = ("s", "m", "l")
    options: tuple[Option, ...] = ()
    command: Optional[Callable[[Mapping[str, str]], str]] = None  # its terminal version: a command's own answer
    tiny: bool = False  # small enough that a phone fits two side by side
    once: bool = False
    live: bool = True  # worth asking again; the ones that run in the browser look after themselves

    @property
    def all_options(self) -> tuple[Option, ...]:
        return (*self.options, *((EVERY,) if self.live else ()), NAME)


def _say(line: str) -> Callable[[Mapping[str, str]], str]:
    """The command of a widget: 'fills {symbol} {rows}' with its choices filled in."""
    return lambda chosen: " ".join(line.format(**chosen).split())


KINDS: dict[str, Kind] = {k.key: k for k in (
    # Your trading
    Kind("tape", "Blotter", "Your last fills, newest first", GROUPS[0], options=(SYMBOL, ROWS), command=_say("fills {symbol} {rows}")),
    Kind("trips", "Closed trades", "Entry to exit, with what each made", GROUPS[0], options=(SYMBOL, ROWS), command=_say("trips {symbol} {rows}")),
    Kind("positions", "Positions", "What is still open in your saved orders", GROUPS[0], size="s", command=_say("pos")),
    Kind("last", "Last trade", "The newest trade you closed", GROUPS[0], size="s", tiny=True, command=_say("last")),
    Kind("equity", "Equity curve", "Closed P&L, added up", GROUPS[0], options=(
        _pick("span", "From", "all", week="This week", month="30 days", all="The start"),), command=_say("curve {span}")),
    Kind("days", "Day map", "Every trading day in colour", GROUPS[0], options=(
        _pick("weeks", "Weeks", "8", _4="4", _8="8", _13="13"), _pick("show", "Colour by", "pnl", pnl="P&L", trades="Trades")),
        command=_say("pnl {weeks}w")),
    Kind("symbols", "By symbol", "What each instrument made", GROUPS[0], options=(
        _pick("by", "Order by", "pnl", pnl="P&L", trades="Trades", rate="Win rate"), _pick("rows", "Rows", "6", _4="4", _6="6", _12="12")),
        command=_say("symbols {by} {rows}")),
    Kind("hours", "P&L by time", "When you make and lose money", GROUPS[0], options=(
        _pick("by", "Split by", "hour", hour="Hour", weekday="Weekday"),), command=_say("hours {by}")),
    Kind("stats", "Statistics", "Your closed trades in figures", GROUPS[0], size="s", options=(
        _pick("much", "Figures", "short", short="The main six", all="All of them"),), command=_say("stats {much}")),
    Kind("pictures", "Latest pictures", "The last ones you sent", GROUPS[0], options=(
        _pick("rows", "Pictures", "6", _3="3", _6="6", _12="12"),), command=_say("find")),
    # The battle
    Kind("board", "Standings", "This week's returns and weeks won", GROUPS[1], size="s", command=_say("board")),
    Kind("battle", "Battle tape", "Everyone's saved fills this week", GROUPS[1], options=(ROWS,), command=_say("tape {rows}")),
    Kind("close", "This week", "Your days, and the time left", GROUPS[1], size="s", command=_say("today")),
    Kind("vote", "Weekly market", "Which market counts, and the vote", GROUPS[1], size="s", tiny=True, command=_say("vote")),
    Kind("goal", "Weekly goal", "Your return against a goal you set", GROUPS[1], size="s", tiny=True, options=(
        Option("goal", "Goal, %", "2", low="0.1", high="500"),), command=_say("goal {goal}")),
    # Risk
    Kind("risk", "Risk limits", "Each challenge you follow, against its limits", GROUPS[2], size="s", command=_say("risk")),
    Kind("sizer", "Position size", "Contracts for the money you would risk", GROUPS[2], size="s", live=False, options=(
        Option("symbol", "Symbol", "MNQ", most=12, caps=True), Option("stop", "Stop, points away", "20", low="0.00001", high="1000000"),
        Option("risk", "Risk, % of balance", "1", low="0.05", high="100")), command=_say("size {symbol} {stop} {risk}")),
    Kind("fit", "Firms for you", "Prop firm plans against your own trades", GROUPS[2], size="s", options=(
        _pick("show", "Show", "best", best="Best", worst="Worst"),), command=_say("fit {show}")),
    # Market
    Kind("sessions", "Sessions", "Which exchanges are open", GROUPS[3], size="s", options=(
        _pick("which", "Exchanges", "all", all="All seven", main="NYSE, CME, LSE"),), command=_say("clock {which}")),
    Kind("calendar", "Calendar", "The next large US releases", GROUPS[3], size="s", options=(
        _pick("rows", "Releases", "5", _3="3", _5="5", _10="10"),), command=_say("cal {rows}")),
    Kind("feed", "Market feed", "A simulated market around your last fill", GROUPS[3], live=False, options=(
        SYMBOL, _pick("view", "Show", "all", all="Everything", chart="Chart", book="Order book", prints="Prints")), once=True),
    # Tools
    Kind("cli", "Command line", "Ask for anything by typing", GROUPS[4], size="l", sizes=("m", "l"), once=True, live=False),
    Kind("watch", "Command output", "Any command's answer, kept in view", GROUPS[4], options=(
        Option("run", "Command", "fills 12", most=80),), command=lambda chosen: chosen["run"]),
    Kind("note", "Note", "Your own words, kept here", GROUPS[4], size="s", live=False, options=(
        Option("text", "Note", "", most=1000, lines=True),)),
    # System
    Kind("log", "Execution log", "What the app did, as it happened", GROUPS[5], options=(
        _pick("only", "Lines", "all", all="All", reading="Reading", book="Orders"), ROWS), command=_say("log {only} {rows}")),
    Kind("system", "System", "The server, measured now", GROUPS[5], size="s", command=_say("sys")),
    Kind("link", "Connection", "Round trips from this device, live", GROUPS[5], size="s", tiny=True, live=False, options=(
        _pick("pace", "Every", "10", _5="5 s", _10="10 s", _30="30 s"),)),
)}

# Whole boards to start from. A name after a dot is the size, after a slash the terminal look.
LAYOUTS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "overview": ("Overview", "How the week and your trading stand",
                 ("close", "board", "goal", "equity", "tape", "stats", "vote", "last", "sessions", "calendar")),
    "desk": ("Trading desk", "A command line, tape, risk and a market",
             ("cli", "tape", "feed", "risk", "positions", "sessions", "stats", "hours", "log", "calendar", "system")),
    "review": ("Review", "What worked, and when",
               ("equity", "days", "symbols", "hours", "stats.m", "trips", "pictures")),
    "risk": ("Risk", "Limits, size and what comes next",
             ("risk.m", "sizer", "goal", "fit", "positions", "calendar", "days")),
    "monitor": ("Terminal wall", "Everything as terminal output",
                ("cli", "tape/", "log/", "system/", "link", "sessions/", "positions/", "stats/", "board/")),
}


@dataclass
class Item:
    id: int
    kind: str
    size: str
    look: str = "panel"
    opt: dict[str, str] = field(default_factory=dict)

    @property
    def spec(self) -> Kind:
        return KINDS[self.kind]

    @property
    def chosen(self) -> dict[str, str]:
        """Every option of the kind, with what this one has or what it starts with."""
        return {o.key: self.opt.get(o.key, o.start) for o in self.spec.all_options}

    @property
    def dom(self) -> str:
        """Its name on the page."""
        return f"w-{self.id or self.kind}"

    @property
    def title(self) -> str:
        return self.chosen["name"] or self.spec.title

    @property
    def command(self) -> str:
        return self.spec.command(self.chosen) if self.spec.command else ""

    @property
    def terminal(self) -> bool:
        return self.kind == "watch" or (self.look == "term" and self.has_terminal)

    @property
    def has_terminal(self) -> bool:
        """It has both versions. A command's output is terminal output whatever was chosen."""
        return self.kind != "watch" and (self.spec.command is not None or self.kind in ("link", "note"))

    @property
    def summary(self) -> str:
        """What was chosen for it, in the words of its form: 'NQ, 24 rows'."""
        out = []
        for o in self.spec.options:
            value = self.opt.get(o.key, "")
            if value and not o.lines:
                out.append(f"{dict(o.choices)[value]} {o.label.lower()}" if o.key in ("rows", "weeks") else dict(o.choices).get(value, value))
        return ", ".join(out)

    def kept(self) -> dict:
        return {"id": self.id, "kind": self.kind, "size": self.size, "look": self.look, "opt": self.opt}


def start(layout: str) -> list[Item]:
    out = []
    for n, name in enumerate(LAYOUTS.get(layout, LAYOUTS["overview"])[2], 1):
        name, slash, _ = name.partition("/")
        key, _, size = name.partition(".")
        out.append(Item(n, key, size or KINDS[key].size, "term" if slash else "panel"))
    return out


def read(kept: Any) -> list[Item]:
    """The stored board, without anything this version does not know."""
    out: list[Item] = []
    for row in kept if isinstance(kept, list) else ():
        kind = KINDS.get(row.get("kind")) if isinstance(row, dict) else None
        if kind is None or len(out) >= MOST or (kind.once and any(i.kind == kind.key for i in out)):
            continue
        try:
            number = int(row.get("id"))
        except (TypeError, ValueError):
            number = 0
        if number < 1 or any(i.id == number for i in out):
            number = _next(out)
        opt = {}
        for option in kind.all_options:
            if isinstance(row.get("opt"), dict) and option.key in row["opt"]:
                try:
                    opt[option.key] = option.read(row["opt"][option.key])
                except BoardError:
                    pass
        size = row.get("size") if row.get("size") in kind.sizes else kind.size
        out.append(Item(number, kind.key, size, row.get("look") if row.get("look") in LOOKS else "panel", opt))
    return out


def _next(items: Sequence[Item]) -> int:
    return max((i.id for i in items), default=0) + 1


def find(items: Sequence[Item], number: int) -> Item:
    item = next((i for i in items if i.id == number), None)
    if item is None:
        raise BoardError("That widget is not on your board any more.")
    return item


def add(items: list[Item], kind: str) -> Item:
    if kind not in KINDS:
        raise BoardError("There is no such widget.")
    if len(items) >= MOST:
        raise BoardError(f"A board holds {MOST} widgets. Remove one first.")
    if KINDS[kind].once and any(i.kind == kind for i in items):
        raise BoardError(f"{KINDS[kind].title} is on your board already.")
    item = Item(_next(items), kind, KINDS[kind].size)
    items.append(item)
    return item


def remove(items: list[Item], number: int) -> Item:
    item = find(items, number)
    items.remove(item)
    return item


def move(items: list[Item], number: int, to: int) -> None:
    item = find(items, number)
    items.remove(item)
    items.insert(max(0, min(len(items), to)), item)


def resize(items: Sequence[Item], number: int, size: str) -> None:
    item = find(items, number)
    if size not in item.spec.sizes:
        raise BoardError(f"{item.spec.title} does not come in that size.")
    item.size = size


def dress(items: Sequence[Item], look: str, number: Optional[int] = None) -> None:
    """One widget, or every one that can, as a panel or as terminal output."""
    if look not in LOOKS:
        raise BoardError("Pick Panel or Terminal.")
    for item in [find(items, number)] if number is not None else items:
        item.look = look if item.has_terminal else "panel"


def choose(items: Sequence[Item], number: int, given: Mapping[str, Any]) -> Item:
    """Keep the options that were sent. All of them are checked before any is kept."""
    item = find(items, number)
    fresh = {o.key: o.read(given[o.key]) for o in item.spec.all_options if o.key in given}
    item.opt = {k: v for k, v in {**item.opt, **fresh}.items() if v != next(o.start for o in item.spec.all_options if o.key == k)}
    return item


# ---------------------------------------------------------------------------
# What is kept
# ---------------------------------------------------------------------------

def load(db: Session, player_id: int, first: str = "overview") -> list[Item]:
    """A player's board, or the ready one they begin with until they change something."""
    row = db.get(Board, player_id)
    return start(first) if row is None else read(row.widgets)


def save(db: Session, player_id: int, items: Sequence[Item], first: str = "overview") -> None:
    """Keep a board, and the one before it for Undo."""
    row = db.get(Board, player_id)
    kept = [i.kept() for i in items]
    if row is None:
        row = Board(player_id=player_id, before=[i.kept() for i in start(first)])
        db.add(row)
    elif row.widgets == kept:
        return
    else:
        row.before = row.widgets
    row.widgets, row.changed_at = kept, utcnow()
    db.commit()


def can_undo(db: Session, player_id: int) -> bool:
    row = db.get(Board, player_id)
    return row is not None and row.before is not None


def undo(db: Session, player_id: int) -> None:
    """Back to the board before the last change; once more brings the change back."""
    row = db.get(Board, player_id)
    if row is None or row.before is None:
        raise BoardError("There is nothing to undo.")
    row.widgets, row.before, row.changed_at = row.before, row.widgets, utcnow()
    db.commit()
