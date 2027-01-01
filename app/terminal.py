"""The command line: what each command answers, from the same figures as the widgets (app/desk.py).

It behaves the way a shell does: a table for an answer, `command not found` for a slip, `usage:` for
half a command, an exit status and the time it really took. Commands read. The few that change
something change only the player's own board (add, rm, pin, layout) or this device's look (term,
feed, exit); none can touch an order, a day or a vote. A widget shown as terminal output is a
command's own answer too (app/board.py names it), so there is one way of saying each thing.
"""
from __future__ import annotations

import difflib
import os
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Callable, Optional, Sequence
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from . import board, finder, instruments, memory, present, rulebook, services
from .desk import WEEKDAYS, ZERO, Desk, Event, Figures

BUILD = os.environ.get("RENDER_GIT_COMMIT", "")[:7] or "local"
OK, NOTHING, USAGE, UNKNOWN = 0, 1, 2, 127  # a shell's own exit statuses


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
    status: int = OK
    again: bool = False  # the board changed: draw the page again

    def say(self, text: str, tone: str = "", href: str = "") -> "Answer":
        self.lines.append(Line(text, tone, href))
        return self

    @property
    def rows(self) -> int:
        return sum(1 for line in self.lines if line.text and line.tone not in ("head", "dim"))


def nothing(text: str) -> Answer:
    return Answer(status=NOTHING).say(text, "dim")


def usage(name: str, why: str = "") -> Answer:
    out = Answer(status=USAGE)
    if why:
        out.say(f"{name}: {why}", "warn")
    return out.say(f"usage: {COMMANDS[name].usage}", "dim" if why else "warn")


PAGES = {
    "desk": "/desk", "week": "/", "submit": "/submit", "challenges": "/challenges", "firms": "/challenges/firms", "fit": "/challenges/fit", "breakdown": "/breakdown",
    "history": "/history", "market": "/market", "days": "/days", "pictures": "/pictures", "changes": "/changes", "appearance": "/appearance", "you": "/settings",
}
SHORT = {"p": "pos", "positions": "pos", "f": "fills", "trades": "trips", "t": "trips", "limits": "risk", "r": "risk",
         "status": "sys", "system": "sys", "diag": "sys", "sessions": "clock", "calendar": "cal", "news": "cal", "standings": "board",
         "chal": "challenges", "challenge": "challenges", "home": "week", "settings": "you", "pics": "pictures", "h": "help", "?": "help", "man": "help",
         "quit": "exit", "st": "stats", "open": "go", "cd": "go", "equity": "curve", "ls": "widgets", "watch": "pin", "remove": "rm", "time": "date"}


@dataclass(frozen=True)
class Command:
    usage: str
    about: str
    group: str
    more: str = ""  # what help <command> adds
    reads: bool = True  # may stand in a widget


COMMANDS: dict[str, Command] = {
    "pos": Command("pos", "what is still open", "trading"),
    "fills": Command("fills [symbol] [n]", "your last fills", "trading", "fills NQ 20 lists the last twenty in anything named NQ. Each opens its order."),
    "trips": Command("trips [symbol] [n]", "your last closed trades", "trading"),
    "last": Command("last", "the newest closed trade", "trading"),
    "pnl": Command("pnl [weeks]w", "closed P&L by day", "trading", "pnl is the last ten days, pnl 8w a table of eight weeks."),
    "curve": Command("curve [week|month|all]", "closed P&L, added up", "trading"),
    "symbols": Command("symbols [pnl|trades|rate] [n]", "what each instrument made", "trading"),
    "hours": Command("hours [hour|weekday]", "when you make and lose money", "trading"),
    "stats": Command("stats [short]", "expectancy, payoff, drawdown", "trading"),
    "order": Command("order <id>", "open one order", "trading", "The first digits of its ID are enough."),
    "find": Command("find <words>", "search your pictures", "trading"),
    "board": Command("board", "the battle this week", "battle"),
    "tape": Command("tape [n]", "everyone's fills this week", "battle"),
    "today": Command("today", "your days this week, and the time left", "battle"),
    "vote": Command("vote", "which market counts, and the vote", "battle"),
    "goal": Command("goal <percent>", "your return against a goal", "battle"),
    "risk": Command("risk", "room left in each challenge", "risk"),
    "size": Command("size <symbol> <stop> [risk%]", "contracts for the money at risk", "risk",
                    "size NQ 20 1% takes your saved balance, a stop 20 points away and 1% of it at risk."),
    "fit": Command("fit best|worst", "plans against your own trades", "risk"),
    "firm": Command("firm <name or rule>", "prop firms by name or rule", "risk", "firm topstep, or firm no time limit 50k."),
    "clock": Command("clock [main]", "which exchanges are open", "market"),
    "cal": Command("cal [n]", "the next large US releases", "market"),
    "date": Command("date", "the time here, on your charts and in New York", "market"),
    "log": Command("log [reading|book] [n]", "what the app did", "system"),
    "sys": Command("sys", "measure the server", "system"),
    "whoami": Command("whoami", "who is signed in", "system"),
    "widgets": Command("widgets", "what is on your board", "desk"),
    "add": Command("add <widget>", "put a widget on your board", "desk", reads=False),
    "rm": Command("rm <number>", "take one off", "desk", "widgets lists the numbers.", reads=False),
    "pin": Command("pin <command>", "keep an answer on your board", "desk", "pin fills NQ 20 makes a widget of it. It can refresh itself.", reads=False),
    "layout": Command("layout <name>", "start from a ready board", "desk", reads=False),
    "term": Command("term <name>", "another terminal", "desk", reads=False),
    "feed": Command("feed on|off", "the simulated market", "desk", reads=False),
    "go": Command("go <page>", "open a page, or type its name", "desk", reads=False),
    "clear": Command("clear", "empty this window", "desk", reads=False),
    "exit": Command("exit", "leave the LARP style", "desk", reads=False),
}
MOST = 200  # characters of a command that are read
SHORT_STATS = ("Closed trades", "Net", "Won", "Expectancy", "Profit factor", "Largest drawdown")


# ---------------------------------------------------------------------------
# Laying lines out
# ---------------------------------------------------------------------------

def _table(rows: Sequence[Sequence[str]], right: Sequence[int] = ()) -> list[str]:
    """Columns that line up in a monospaced face."""
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return ["  ".join(cell.rjust(w) if i in right else cell.ljust(w) for i, (cell, w) in enumerate(zip(row, widths))).rstrip()
            for row in rows]


def _printed(lines: Sequence[str], tones: Sequence[str] = ()) -> Answer:
    out = Answer().say(lines[0], "head")
    for i, line in enumerate(lines[1:]):
        out.say(line, tones[i] if i < len(tones) else "")
    return out


def _wanted(words: Sequence[str], most: int = 48, start: int = 10) -> tuple[str, int]:
    """The word and the count somebody typed, in either order."""
    count = next((int(w) for w in words if w.isdigit() and len(w) < 4), start)
    word = next((w.upper() for w in words if not w.isdigit()), "")
    return word, max(1, min(most, count))


def _tone(value: Optional[Decimal]) -> str:
    return "" if not value else "pos" if value > 0 else "neg"


def _whole(value: Decimal) -> str:
    """Whole dollars, for a table with little room: +1,240."""
    return f"{value:+,.0f}".replace("-", "\u2212")


def meter(share: float, width: int = 20) -> str:
    full = max(0, min(width, round(share * width)))
    return "[" + "#" * full + "-" * (width - full) + "]"


# ---------------------------------------------------------------------------
# Answering
# ---------------------------------------------------------------------------

def run(desk: Desk, typed: str) -> Answer:
    """Answer one command."""
    words = typed.strip()[:MOST].split()
    if not words:
        return Answer()
    name = words[0].lower().lstrip("/")
    name, rest = SHORT.get(name, name), words[1:]
    if name == "go" and rest:
        where = SHORT.get(rest[0].lower().strip("/"), rest[0].lower().strip("/"))
        if where in PAGES:
            return Answer(go=PAGES[where])
        return Answer(status=NOTHING).say(f"go: {rest[0]}: no such page", "warn").say("Pages: " + ", ".join(PAGES), "dim")
    if name in PAGES and not rest:
        return Answer(go=PAGES[name])
    answer = _ANSWERS.get(name)
    if answer is None:
        near = difflib.get_close_matches(name, [*COMMANDS, *PAGES], 1)
        out = Answer(status=UNKNOWN).say(f"{words[0][:40]}: command not found", "warn")
        return out.say(f"Did you mean {near[0]}?" if near else "Type help for the list.", "dim")
    return answer(desk, rest)


def _name(typed: str) -> str:
    name = typed.strip().split(" ")[0].lower().lstrip("/")
    return SHORT.get(name, name)


def reads(typed: str) -> bool:
    """A command that changes something is only taken from a POST, so a link can never run one."""
    command = COMMANDS.get(_name(typed))
    return command is None or command.reads or _name(typed) == "go"


def shown(desk: Desk, typed: str) -> Answer:
    """A command's answer inside a widget: only the ones that read, and never a page change."""
    name = _name(typed)
    if not name:
        return nothing("Say which command to run, under Options.")
    if not reads(typed):
        return Answer(status=USAGE).say(f"{name} changes something, so it cannot run in a widget.", "warn")
    answer = run(desk, typed)
    return nothing(f"{name} opens a page. Pick a command that prints.") if answer.go else answer


def boot(desk: Desk) -> list[Line]:
    """What the desk checks as it opens. Each line is measured or counted now."""
    said: list[tuple[str, str, str]] = []
    states = {"ok": " OK ", "warn": "WARN", "bad": "FAIL"}
    for reading in desk.system:
        if reading.name == "Database" or reading.name == "Your archive" or reading.name.endswith("readings") or reading.name == "Readers":
            said.append((states[reading.state], reading.name.lower(), reading.value))
    loose = desk.rec.book.unmatched
    said.append((" OK " if not loose else "WARN", "book", "every close has its entry" if not loose else f"{present.plural(loose, 'close')} without an entry"))
    official = desk.base["market"]
    said.append(("INFO", "scoring", f"week {desk.base['current_number']}, {official.name + ' only' if official else 'every market'}"))
    globex = next(c for c in desk.clocks if c.exchange.key == "CME")
    said.append(("INFO", "globex", ("open, closes in " if globex.open else "shut, opens in ") + globex.left))
    width = max(len(name) for _, name, _ in said)
    tones = {"WARN": "warn", "FAIL": "neg"}
    return [Line(f"TradeBattle desk, build {BUILD}", "head"),
            *(Line(f"[{state}] {name.ljust(width)}  {value}", tones.get(state, "")) for state, name, value in said),
            Line("Ready. Type help, or a page's name.", "dim")]


def _help(desk: Desk, rest: Sequence[str]) -> Answer:
    if rest:
        name = SHORT.get(rest[0].lower(), rest[0].lower())
        if name not in COMMANDS:
            return Answer(status=NOTHING).say(f"help: nothing on {rest[0][:40]}", "warn")
        c = COMMANDS[name]
        also = [short for short, full in SHORT.items() if full == name]
        out = Answer().say(name, "head").say(f"  {c.about}").say(f"  usage: {c.usage}")
        if c.more:
            out.say(f"  {c.more}")
        return out.say(f"  also: {', '.join(also)}", "dim") if also else out
    out = Answer()
    wide = max(len(c.usage) for c in COMMANDS.values())
    for group in dict.fromkeys(c.group for c in COMMANDS.values()):
        out.say(group.upper(), "head")
        for c in COMMANDS.values():
            if c.group == group:
                out.say(f"  {c.usage.ljust(wide)}  {c.about}")
    return out.say("Pages: " + ", ".join(PAGES), "dim").say("Up brings back the last command, Tab finishes a word. help <command> says more.", "dim")


def _at(when: Optional[datetime]) -> str:
    """A time in a table, as the log writes it: it leaves a phone room for the columns after it."""
    return present.DASH if when is None else f"{when:%m-%d %H:%M}"


# ---- Trading ----------------------------------------------------------------------------------

def _pos(desk: Desk, rest: Sequence[str]) -> Answer:
    if not desk.open_legs:
        return Answer().say("Flat. Nothing is open in your saved orders.", "dim")
    rows = [("SYMBOL", "SIDE", "QTY", "AVG", "OPENED")]
    rows += [(instruments.bare(leg.trip.symbol), leg.trip.side.upper(), present.number(leg.trip.size), present.price(leg.trip.entry_price),
              _at(leg.opened)) for leg in desk.open_legs]
    return _printed(_table(rows, right=(2, 3)))


def _fills(desk: Desk, rest: Sequence[str]) -> Answer:
    symbol, count = _wanted(rest)
    found = desk.fills(symbol, count)
    if not found:
        return nothing(f"No fills{f' in {symbol}' if symbol else ''} saved yet.")
    rows = [("TIME", "SIDE", "QTY", "SYMBOL", "PRICE", "P&L")]
    rows += [(_at(p.fill.closing_time), p.fill.side.upper(), present.number(p.fill.qty), p.symbol,
              present.price(p.fill.fill_price), present.money(p.money) if p.money is not None else "") for p in found]
    out = _printed(_table(rows, right=(2, 4, 5)), [_tone(p.money) for p in found])
    for line, p in zip(out.lines[1:], found):
        line.href = f"/orders/{p.fill.id}"
    return out


def _trips(desk: Desk, rest: Sequence[str]) -> Answer:
    symbol, count = _wanted(rest)
    done = desk.trips(symbol, count)
    if not done:
        return nothing(f"No closed trades{f' in {symbol}' if symbol else ''} yet.")
    rows = [("CLOSED", "SYMBOL", "SIDE", "QTY", "HELD", "P&L")]
    rows += [(_at(leg.closed), instruments.bare(leg.trip.symbol), leg.trip.side.upper(), present.number(leg.trip.peak),
              present.hold(leg.trip.held), present.money(leg.net)) for leg in done]
    return _printed(_table(rows, right=(3, 4, 5)), [_tone(leg.net) for leg in done])


def _last(desk: Desk, rest: Sequence[str]) -> Answer:
    if not desk.closed:
        return nothing("No closed trades yet.")
    leg = desk.closed[0]
    t = leg.trip
    out = Answer().say(f"{instruments.bare(t.symbol)} {t.side.upper()} {present.number(t.peak)}", "head")
    out.say(f"  in   {present.price(t.entry_price)}  {present.short_stamp(leg.opened) if not t.open_unknown else 'time not in the pictures'}")
    out.say(f"  out  {present.price(t.exit_price)}  {present.short_stamp(leg.closed)}")
    return out.say(f"  net  {present.money(leg.net)}", _tone(leg.net))


def _pnl(desk: Desk, rest: Sequence[str]) -> Answer:
    if not desk.days:
        return nothing("No closed trades yet.")
    total = sum(desk.days.values(), ZERO)
    weeks = next((int(w[:-1]) for w in rest if w[:-1].isdigit() and w[-1:].lower() == "w"), 0)
    if weeks:
        columns = desk.day_map(min(26, weeks))
        names = [name.upper() for name in WEEKDAYS[:len(columns[0])]]
        rows, tones = [("WEEK", *names, "TOTAL")], []
        for column in columns:
            sums = [c.money for c in column if c.money is not None]
            week = sum(sums, ZERO)
            rows.append((present.day(column[0].day), *("" if c.ahead else "." if c.money is None else _whole(c.money) for c in column), _whole(week) if sums else "."))
            tones.append(_tone(week) or "dim")
        return _printed(_table(rows, right=range(1, len(rows[0]))), tones).say(f"All saved days: {present.money(total)}", _tone(total))
    days = list(desk.days.items())[-10:]
    most = max(abs(v) for _, v in days) or Decimal(1)
    rows = [("DAY", "P&L", "")] + [(present.day(d), present.money(v), "\u2588" * max(1, int(abs(v) / most * 16)) if v else "") for d, v in days]
    out = _printed(_table(rows, right=(1,)), [_tone(v) for _, v in days])
    return out.say(f"All saved days: {present.money(total)}", _tone(total))


BLOCKS = " \u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"


def plot(levels: Sequence[Decimal], width: int = 40, height: int = 6) -> list[str]:
    """A filled chart in block characters, each row with the level at its top edge."""
    values = [float(v) for v in levels]
    if len(values) > width:  # one column a point, the last of each stretch
        values = [values[round((i + 1) * (len(values) - 1) / width)] for i in range(width)]
    elif len(values) > 1:
        values = [values[min(len(values) - 1, i * len(values) // width)] for i in range(width)]
    low, high = min(values), max(values)
    span = (high - low) or 1.0
    filled = [max(1, round((v - low) / span * height * 8)) for v in values]
    labels = [_whole(Decimal(high - span * n / height)) for n in range(height)]
    wide = max(len(text) for text in labels)
    return [f"{label.rjust(wide)} |" + "".join(BLOCKS[max(0, min(8, f - (height - 1 - n) * 8))] for f in filled).rstrip() for n, label in enumerate(labels)]


def _curve(desk: Desk, rest: Sequence[str]) -> Answer:
    span = (rest[0].lower() if rest else "all")
    if span not in ("week", "month", "all"):
        return usage("curve", f"{span}: not a span")
    found = desk.curve(span)
    if found is None:
        return nothing("No closed trades in that time.")
    tone = _tone(found["net"])
    out = Answer().say(f"{present.day(found['since'])} to {present.day(found['until'])}, {present.plural(found['count'], 'trade')}", "head")
    for line in plot(found["levels"]):
        out.say(line, tone)
    out.say(f"Net {present.money(found['net'])}", tone)
    return out.say(f"High {present.money(found['high'])}, low {present.money(found['low'])}, deepest fall {present.money(-found['fall']) if found['fall'] else 'none'}", "dim")


def _symbols(desk: Desk, rest: Sequence[str]) -> Answer:
    word, count = _wanted(rest)
    if word and word not in ("PNL", "TRADES", "RATE"):
        return usage("symbols", f"{word.lower()}: not an order")
    found = desk.symbols(word.lower() or "pnl", count)
    if not found:
        return nothing("No closed trades yet.")
    rows = [("SYMBOL", "TRADES", "WON", "NET")] + [(s.name, str(s.count), f"{s.rate}%", present.money(s.net)) for s in found]
    return _printed(_table(rows, right=(1, 2, 3)), [_tone(s.net) for s in found])


def _hours(desk: Desk, rest: Sequence[str]) -> Answer:
    by = rest[0].lower() if rest else "hour"
    if by not in ("hour", "weekday"):
        return usage("hours", f"{by}: not a split")
    found = desk.split(by)
    if not found:
        return nothing("No closed trades with their opening time yet.")
    most = max(abs(v) for _, v, _ in found) or Decimal(1)
    rows = [("OPENED", "TRADES", "NET", "")]
    rows += [(desk.slot(by, at), str(n), present.money(v), "\u2588" * max(1, int(abs(v) / most * 14)) if v else "") for at, v, n in found]
    return _printed(_table(rows, right=(1, 2)), [_tone(v) for _, v, _ in found])


def stat_rows(f: Figures, much: str = "all") -> list[tuple[str, str]]:
    few = f"needs {Figures.ENOUGH} trades"
    rows = [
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
    return [row for row in rows if row[0] in SHORT_STATS] if much == "short" else rows


def _stats(desk: Desk, rest: Sequence[str]) -> Answer:
    if desk.figures is None:
        return nothing("No closed trades yet.")
    out = Answer()
    for name, value in stat_rows(desk.figures, rest[0].lower() if rest else "all"):
        out.say(f"{name.ljust(20)}{value}")
    return out


def _order(desk: Desk, rest: Sequence[str]) -> Answer:
    if not rest:
        return usage("order")
    wanted = rest[0].lstrip("#")
    found = [f for f in desk.rec.fills if f.order_id == wanted] or [f for f in desk.rec.fills if f.order_id and wanted in f.order_id]
    if len(found) == 1:
        return Answer(go=f"/orders/{found[0].id}")
    if not found:
        return Answer(status=NOTHING).say(f"None of your saved orders has the ID {wanted[:40]}.", "warn")
    out = Answer().say(f"{len(found)} orders match", "head")
    for f in found[:10]:
        out.say(f"{f.order_id}  {instruments.bare(f.symbol)}  {present.short_stamp(f.closing_time)}", href=f"/orders/{f.id}")
    return out


def _find(desk: Desk, rest: Sequence[str]) -> Answer:
    wanted = " ".join(rest)
    page = memory.search(desk.db, desk.player.id, memory.Search(q=wanted), private=True, first=desk.base["ctx"].rules.first)
    if not page.items:
        return nothing(f"No picture matches {wanted[:60]}." if wanted else "No pictures yet.")
    out = Answer().say(present.plural(page.total, "picture"), "head")
    for item in page.items[:12]:
        picture = item.picture
        out.say(f"#{picture.id}  {present.day(picture.day) if picture.day else 'no day'}  {item.title}", href=f"/pictures/{picture.id}")
    return out


# ---- The battle -------------------------------------------------------------------------------

def _board(desk: Desk, rest: Sequence[str]) -> Answer:
    won = desk.base["data"].summary.players
    rows = [("PLAYER", "THIS WEEK", "WON")]
    rows += [(p.player.name[:18], present.pct(p.ret.return_pct) if p.ret.return_pct is not None else "not counted" if desk.week.void else "waiting",
              str(won[p.player.id].weeks_won)) for p in desk.table]
    return _printed(_table(rows, right=(1, 2)), [_tone(p.ret.return_pct) for p in desk.table])


def _tape(desk: Desk, rest: Sequence[str]) -> Answer:
    _, count = _wanted(rest)
    found = desk.battle_tape[:count]
    if not found:
        return nothing("Nobody has saved a fill this week yet.")
    rows = [("TIME", "PLAYER", "SIDE", "QTY", "SYMBOL", "PRICE", "P&L")]
    rows += [(_at(p.fill.closing_time), p.player.name[:12], p.fill.side.upper(), present.number(p.fill.qty), p.symbol,
              present.price(p.fill.fill_price), present.money(p.money) if p.money is not None else "") for p in found]
    return _printed(_table(rows, right=(3, 5, 6)), ["dim" if p.out else _tone(p.money) for p in found])


def _today(desk: Desk, rest: Sequence[str]) -> Answer:
    out = Answer().say(f"Week {desk.base['current_number']}, {desk.base['countdown']}{' left' if desk.base['countdown'] != 'closed' else ''}", "head")
    marks = {"pos": "[ OK ]", "warn": "[WAIT]", "": "[    ]"}
    for d in desk.week_days:
        if d.expected or d.uploads:
            tone = "pos" if d.done else "warn" if d.busy or d.state in ("missing", "failed") else ""
            out.say(f"{marks[tone]} {present.day(d.day)} {WEEKDAYS[d.day.weekday()]}  {d.label}", "warn" if tone == "warn" else "", f"/days?on={d.day.isoformat()}")
    return out


def _vote(desk: Desk, rest: Sequence[str]) -> Answer:
    official, vote = desk.base["market"], desk.base["vote"]
    out = Answer().say(f"Week {desk.base['current_number']} scores {official.name if official else 'every market'}.", "head")
    if vote is None:
        return out.say("Voting is off.", "dim")
    zone = services.app_tz()
    if vote.state == "soon":
        return out.say(f"Vote for week {vote.number} opens {'when the admin sends it' if vote.held else present.weekday_time(vote.opens, zone, desk.now)}.", "dim")
    rows = [("MARKET",)] + [(c.market.name,) for c in vote.choices] if vote.hidden else \
        [("MARKET", "VOTES", "BY")] + [(c.market.name, str(c.count), ", ".join(p.name for p in c.players)) for c in vote.choices]
    for i, line in enumerate(_table(rows, right=(1,))):
        out.say(line, "head" if not i else "")
    if vote.state == "open":
        out.say(f"Week {vote.number}, open until {present.weekday_time(vote.closes, zone, desk.now)}. {len(vote.votes)} of {len(vote.voters)} voted.", "dim")
    return out.say("Vote" if vote.owes(desk.viewer.id) else "The market page", "warn" if vote.owes(desk.viewer.id) else "", "/market")


def _number(word: str) -> Optional[Decimal]:
    try:
        value = Decimal(word.rstrip("%").replace(",", "."))
    except InvalidOperation:
        return None
    return value if value.is_finite() and value > 0 else None


def _goal(desk: Desk, rest: Sequence[str]) -> Answer:
    goal = _number(rest[0]) if rest else None
    if goal is None:
        return usage("goal", "say how many percent" if rest else "")
    mine = desk.mine
    if mine is None:
        return nothing(f"No return yet this week. The goal is {present.plain_pct(goal)}.")
    share = float(max(ZERO, mine) / goal)
    return Answer().say(f"{meter(share)} {share * 100:.0f}%", "pos" if mine >= goal else "").say(f"{present.pct(mine)} of {present.plain_pct(goal)}", _tone(mine))


# ---- Risk and firms ---------------------------------------------------------------------------

def _risk(desk: Desk, rest: Sequence[str]) -> Answer:
    if not desk.followed:
        return nothing("You follow no challenge now.").say("Open challenges to pick one", href="/challenges")
    out = Answer()
    for view in desk.followed:
        r = view.report
        out.say(f"{view.title}, {view.subtitle}", "head", f"/challenges/{view.row.id}")
        goal = r.needed or r.target
        out.say(f"  P&L        {present.money(r.pnl)}" + (f" of {rulebook.usd(goal)}" if goal else ""), _tone(r.pnl))
        if goal and r.progress is not None:
            out.say(f"  Progress   {meter(float(r.progress) / 100)} {float(r.progress):.0f}%")
        if r.room is not None:
            low = r.room_full and r.room < r.room_full / 4
            out.say(f"  Room       {rulebook.usd(r.room)}" + (f" of {rulebook.usd(r.room_full)}" if r.room_full else ""), "warn" if low else "")
        if r.day_room is not None:
            out.say(f"  Today      {rulebook.usd(r.day_room)} may be lost")
        for check in r.asks:
            out.say(f"  Asks you   {check.name}", "warn")
    return out


MICRO = {"NQ": "MNQ", "ES": "MES", "YM": "MYM", "RTY": "M2K", "CL": "MCL", "GC": "MGC", "SI": "SIL", "NG": "MNG", "HG": "MHG", "BTC": "MBT", "ETH": "MET"}


def sized(balance: Decimal, risk: Decimal, symbol: str, stop: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """(size, what one contract risks, what that size risks). Futures come in whole contracts.
    static/desk.js does the same sum as you type."""
    known = symbol in instruments.FUTURES_POINT_VALUE
    one = stop * (instruments.FUTURES_POINT_VALUE[symbol] if known else instruments.point_value(symbol))
    size = (balance * risk / 100 / one).quantize(Decimal(1) if known else Decimal("0.01"), ROUND_DOWN)
    return size, one, size * one


def _size(desk: Desk, rest: Sequence[str]) -> Answer:
    symbol = rest[0].upper() if rest else ""
    stop = _number(rest[1]) if len(rest) > 1 else None
    risk = _number(rest[2]) if len(rest) > 2 else Decimal(1)
    if not symbol or stop is None or risk is None or risk > 100:
        return usage("size", "" if len(rest) < 2 else "the stop and the risk are numbers")
    symbol = instruments.root(symbol) or instruments.bare(symbol)
    balance = Decimal(desk.rec.equity)
    size, one, all_of_it = sized(balance, risk, symbol, stop)
    known = symbol in instruments.FUTURES_POINT_VALUE
    unit = "contract" if known else "unit"
    out = Answer().say(f"{symbol}, stop {present.number(stop)} points away", "head")
    out.say(f"  Balance      {rulebook.usd(balance)}").say(f"  At risk      {rulebook.usd(balance * risk / 100)}, {present.number(risk)}%")
    out.say(f"  One {unit.ljust(8)} {rulebook.usd(one)}")
    if size > 0:
        return out.say(f"  Size         {present.number(size)} {unit}{'' if size == 1 else 's'}, {rulebook.usd(all_of_it)} at risk", "pos")
    out.say(f"  Size         none: one {unit} already risks more", "warn")
    small = MICRO.get(symbol)
    if small and (count := sized(balance, risk, small, stop)[0]):
        out.say(f"  {small.ljust(12)} {present.plural(int(count), 'contract')} would fit")
    return out


def _fit(desk: Desk, rest: Sequence[str]) -> Answer:
    show = rest[0].lower() if rest else "best"
    if show not in ("best", "worst"):
        return usage("fit")
    found = desk.offers(show, 8)
    if not found:
        return nothing("Nothing to compare yet. It needs your closed trades, and the Fits page opened once.").say("Open it", href="/challenges/fit")
    out = Answer().say(f"{show.capitalize()} for your saved trades", "head")
    for o in found:
        out.say(f"{(o.firm.name + ' ' + o.size.label)[:28].ljust(28)}  {o.program.name[:20].ljust(20)}  "
                + (present.plural(len(o.problems), "conflict") if o.problems else "no conflict"), "" if not o.problems else "warn",
                f"/challenges/firms/{o.firm.id}?plan={o.program.id}&size={int(o.size.size)}")
    return out


def _firms_by_rule(wanted: str) -> Answer:
    """'firm no time limit 50k': the search of the Firms page, in lines."""
    want = finder.wanted(wanted)
    keys = finder.matches(want)
    held = [plan for plan in finder.plans() if plan.key in keys]
    if not held:
        return Answer(status=NOTHING).say(f"No firm or rule matches {wanted[:40]}.", "warn").say("All of them", href="/challenges/firms")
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
        return usage("firm").say("All of them", href="/challenges/firms")
    squeeze: Callable[[str], str] = lambda s: "".join(c for c in s.lower() if c.isalnum())
    found = [f for f in rulebook.firms().values() if squeeze(wanted) in squeeze(f.name) or squeeze(wanted) == f.id]
    if not found:
        other = next((f for f in rulebook.listed() if squeeze(wanted) in squeeze(f.name)), None)
        if other:
            return Answer(status=NOTHING).say(f"{other.name}: no rules on file.", "warn").say(other.why, "dim")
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


# ---- The market and the server ------------------------------------------------------------------

MAIN = ("NYSE", "CME", "LSE")


def _clock(desk: Desk, rest: Sequence[str]) -> Answer:
    listed = [c for c in desk.clocks if c.exchange.key in MAIN or not (rest and rest[0].lower() == "main")]
    rows = [("EXCHANGE", "LOCAL", "", "")]
    rows += [(c.exchange.key, f"{c.local:%H:%M}", "OPEN" if c.open else "shut", ("closes in " if c.open else "opens in ") + c.left) for c in listed]
    return _printed(_table(rows), ["pos" if c.open else "dim" for c in listed]).say("Regular hours. Holidays are not in them.", "dim")


def _cal(desk: Desk, rest: Sequence[str]) -> Answer:
    coming = desk.releases(_wanted(rest, 20, 8)[1])
    if not coming:
        return Answer(status=NOTHING).say("The calendar on file has no more dates.", "warn")
    return _printed(_table([("WHEN", "WHAT", "IN")] + [(present.short_stamp(at), name, left) for at, name, left in coming]))


def _date(desk: Desk, rest: Sequence[str]) -> Answer:
    out, seen = Answer(), set()
    for name, zone in (("Charts", desk.zone), ("App", str(services.app_tz())), ("New York", "America/New_York"), ("UTC", "UTC")):
        if zone not in seen:
            seen.add(zone)
            out.say(f"{name.ljust(10)}{desk.now.astimezone(ZoneInfo(zone)):%Y-%m-%d %H:%M:%S}  {zone}")
    return out


LEVELS = {"neg": "ERR ", "warn": "WARN"}


def log_line(e: Event, zone: ZoneInfo) -> str:
    return f"{e.at.astimezone(zone):%m-%d %H:%M:%S} {LEVELS.get(e.tone, 'INFO')} {e.source.lower().ljust(6)} {e.text}"


def _log(desk: Desk, rest: Sequence[str]) -> Answer:
    word, count = _wanted(rest)
    if word and word not in ("READING", "BOOK", "ALL"):
        return usage("log", f"{word.lower()}: no such source")
    zone, out = ZoneInfo(desk.zone), Answer()
    for e in desk.events(count, word.lower() or "all"):
        out.say(log_line(e, zone), e.tone, e.href)
    return out if out.lines else nothing("Nothing yet. The log starts with your first upload.")


def _sys(desk: Desk, rest: Sequence[str]) -> Answer:
    out = Answer()
    states = {"ok": ("[ OK ]", ""), "warn": ("[WARN]", "warn"), "bad": ("[FAIL]", "neg")}
    wide = max((len(r.name) for r in desk.system), default=0) + 2
    for r in desk.system:
        mark, tone = states[r.state]
        out.say(f"{mark} {r.name.ljust(wide)}{r.value}", tone)
    return out


def _whoami(desk: Desk, rest: Sequence[str]) -> Answer:
    return Answer().say(f"{desk.player.name}, {'admin' if desk.viewer.is_admin else 'watching' if desk.viewer.view_only else 'player'}")


# ---- The board, and this device ---------------------------------------------------------------

def _widgets(desk: Desk, rest: Sequence[str]) -> Answer:
    items = desk.items
    if not items:
        return nothing("Your board is empty. add tape, or layout overview.")
    rows = [("NO", "WIDGET", "SIZE", "SHOWN AS")]
    rows += [(str(n), i.title[:28], board.SIZES[i.size].lower(), "terminal" if i.terminal else "panel") for n, i in enumerate(items, 1)]
    return _printed(_table(rows, right=(0,)))


def _changed(desk: Desk, items: list[board.Item], text: str) -> Answer:
    board.save(desk.db, desk.player.id, items, desk.first)
    return Answer(again=True).say(text, "pos").say("Undo is on the desk, under Edit.", "dim")


def _add(desk: Desk, rest: Sequence[str]) -> Answer:
    wanted = " ".join(rest).lower()
    names = {**{k.title.lower(): k.key for k in board.KINDS.values()}, **{key: key for key in board.KINDS}}
    key = names.get(SHORT.get(wanted, wanted), names.get(wanted))
    if key is None:
        near = difflib.get_close_matches(wanted, names, 1)
        return usage("add", f"{wanted[:40]}: no such widget" if wanted else "").say(
            f"Did you mean {near[0]}?" if near else "Widgets: " + ", ".join(board.KINDS), "dim")
    items = list(desk.items)
    try:
        item = board.add(items, key)
    except board.BoardError as exc:
        return Answer(status=NOTHING).say(str(exc), "warn")
    return _changed(desk, items, f"{item.title} is on your board, number {len(items)}.")


def _rm(desk: Desk, rest: Sequence[str]) -> Answer:
    items = list(desk.items)
    if not rest or not rest[0].isdigit() or not 1 <= int(rest[0]) <= len(items):
        return usage("rm", f"{rest[0][:20]}: no widget with that number" if rest else "")
    item = items.pop(int(rest[0]) - 1)
    return _changed(desk, items, f"{item.title} is off your board.")


def _pin(desk: Desk, rest: Sequence[str]) -> Answer:
    if not rest:
        return usage("pin")
    typed = " ".join(rest)
    answer = shown(desk, typed)
    if answer.status in (USAGE, UNKNOWN):
        return answer
    items = list(desk.items)
    try:
        item = board.add(items, "watch")
        board.choose(items, item.id, {"run": typed})
    except board.BoardError as exc:
        return Answer(status=NOTHING).say(str(exc), "warn")
    return _changed(desk, items, f"{typed} is on your board, number {len(items)}.")


def _layout(desk: Desk, rest: Sequence[str]) -> Answer:
    wanted = " ".join(rest).lower()
    key = next((k for k, (name, _, _) in board.LAYOUTS.items() if wanted in (k, name.lower())), None)
    if key is None:
        return usage("layout").say("Layouts: " + ", ".join(board.LAYOUTS), "dim")
    return _changed(desk, board.start(key), f"Your board is now {board.LAYOUTS[key][0]}.")


TERMS = {"slate": "Slate", "amber": "Amber", "green": "Phosphor", "navy": "Navy"}


def _term(desk: Desk, rest: Sequence[str]) -> Answer:
    wanted = rest[0].lower() if rest else ""
    key = next((k for k, name in TERMS.items() if wanted in (k, name.lower())), None)
    if key is None:
        return usage("term").say("Terminals: " + ", ".join(TERMS), "dim")
    return Answer(set={"term": key}).say(f"{TERMS[key]} terminal.", "dim")


def _feed(desk: Desk, rest: Sequence[str]) -> Answer:
    word = (rest[0].lower() if rest else "")
    if word not in ("on", "off"):
        return usage("feed")
    return Answer(set={"feed": word}).say(f"Simulated market {word}.", "dim")


_ANSWERS: dict[str, Callable[[Desk, Sequence[str]], Answer]] = {
    "help": _help, "pos": _pos, "fills": _fills, "trips": _trips, "last": _last, "pnl": _pnl, "curve": _curve, "symbols": _symbols, "hours": _hours,
    "stats": _stats, "order": _order, "find": _find, "pictures": _find, "board": _board, "tape": _tape, "today": _today, "vote": _vote, "goal": _goal,
    "risk": _risk, "size": _size, "fit": _fit, "firm": _firm, "clock": _clock, "cal": _cal, "date": _date, "log": _log, "sys": _sys, "whoami": _whoami,
    "widgets": _widgets, "add": _add, "rm": _rm, "pin": _pin, "layout": _layout, "term": _term, "feed": _feed,
    "go": lambda desk, rest: usage("go").say("Pages: " + ", ".join(PAGES), "dim"),
    "clear": lambda desk, rest: Answer(),
    "exit": lambda desk, rest: Answer(set={"style": ""}).say("Leaving the terminal.", "dim"),
}
