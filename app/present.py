"""Formatting for templates. Templates call these; they contain no arithmetic of their own."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional, Sequence

MINUS = "−"  # a real minus sign, the same width as "+" in the mono face
DASH = "—"
CENT = Decimal("0.01")
PLAYER_TOKENS = ("p1", "p2", "p3", "p4")  # the identity colours defined in static/app.css


def _two_places(value: Decimal) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def sign_class(value: Optional[Decimal]) -> str:
    if value is None:
        return "none"
    rounded = _two_places(value)
    return "pos" if rounded > 0 else "neg" if rounded < 0 else "zero"


def signed(value: Optional[Decimal], suffix: str = "") -> str:
    """Always two decimals and an explicit sign: +4.21%, −1.08%, 0.00%."""
    if value is None:
        return DASH
    rounded = _two_places(value)
    body = f"{abs(rounded):,.2f}{suffix}"
    if rounded > 0:
        return "+" + body
    if rounded < 0:
        return MINUS + body
    return body


def pct(value: Optional[Decimal]) -> str:
    return signed(value, "%")


def money(value: Optional[Decimal]) -> str:
    """Unsigned amount with thousands separators: 101,234.50."""
    if value is None:
        return DASH
    rounded = _two_places(value)
    return (MINUS if rounded < 0 else "") + f"{abs(rounded):,.2f}"


def plain_pct(value: Optional[Decimal]) -> str:
    """An unsigned percentage such as a win rate: 62.50%."""
    return DASH if value is None else f"{_two_places(value):.2f}%"


def ratio(value: Optional[Decimal]) -> str:
    """A plain ratio such as a profit factor: 1.85."""
    return DASH if value is None else f"{_two_places(value):,.2f}"


def hold(value: Optional[timedelta]) -> str:
    """How long a trip was held: '45 s', '12 min', '3.5 h', '2.1 days'."""
    if value is None:
        return DASH
    seconds = value.total_seconds()
    if seconds < 60:
        return f"{seconds:.0f} s"
    if seconds < 3600:
        return f"{seconds / 60:.0f} min"
    if seconds < 86400:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 86400:.1f} days"


def short_stamp(value: Optional[datetime]) -> str:
    """A trade time without the seconds and year: 'Mon Nov 9, 10:05'."""
    return DASH if value is None else f"{value:%a} {value:%b} {value.day}, {value:%H:%M}"


def number(value: Optional[Decimal]) -> str:
    """A quantity or price exactly as stored, without padding zeros."""
    if value is None:
        return DASH
    text = format(Decimal(value).normalize(), "f")
    return text


def price(value: Optional[Decimal]) -> str:
    """A price with at least two decimals and no trailing-zero padding beyond that."""
    if value is None:
        return DASH
    value = Decimal(value).normalize()
    places = max(2, -value.as_tuple().exponent)
    return f"{value:,.{places}f}"


def day(value: date) -> str:
    return f"{value:%b} {value.day}"


def weekday(value: date) -> str:
    """'Mon Nov 9'."""
    return f"{value:%a} {day(value)}"


def week_range(start: date, end: date) -> str:
    return f"{day(start)} – {day(end)}"


def stamp(value: Optional[datetime]) -> str:
    return DASH if value is None else f"{value:%Y-%m-%d %H:%M:%S}"


def local_stamp(value: Optional[datetime], zone: tzinfo) -> str:
    """When something happened, in the battle's own timezone: 'Tue Nov 17, 23:26 EET'.

    For moments the app records itself (confirmed, generated). Trade times are
    shown with stamp() exactly as the capture printed them.
    """
    if value is None:
        return DASH
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value.astimezone(zone)
    return f"{local:%a} {local:%b} {local.day}, {local:%H:%M} {local.tzname()}"


def weekday_time(value: datetime, zone: tzinfo, now: Optional[datetime] = None) -> str:
    """A moment within the week ahead or behind: 'Monday 09:00'; further off, with its date."""
    local = value.astimezone(zone)
    away = abs((local.date() - (now or datetime.now(timezone.utc)).astimezone(zone).date()).days)
    return f"{local:%A} {local:%H:%M}" if away < 7 else f"{local:%A} {local.day} {local:%B}, {local:%H:%M}"


def word(value: Optional[str]) -> str:
    """A stored lowercase word as TradingView prints it: buy -> Buy, stop limit -> Stop Limit."""
    return DASH if not value else value.title()


def streak(outcomes: Sequence[Optional[str]]) -> str:
    """The current run of identical results, newest week backwards: W3, L1, D1 or a dash.

    Weeks without a result (someone did not submit) are skipped, as in scoring.
    """
    played = [o for o in outcomes if o]
    if not played:
        return DASH
    last = played[-1]
    run = 0
    for outcome in reversed(played):
        if outcome != last:
            break
        run += 1
    return {"won": "W", "lost": "L", "draw": "D"}.get(last, "?") + str(run)


def names(players: Sequence) -> str:
    """'David', 'David and Rival', 'Ann, Bo and Cy'."""
    labels = [p.name for p in players]
    if len(labels) <= 1:
        return "".join(labels)
    return ", ".join(labels[:-1]) + " and " + labels[-1]


def result(detail) -> str:
    """Where a week stands. With a winner, the words after the name ("won by 0.52 percentage points");
    without one, the whole sentence. A week still open says "leads"."""
    if detail.void:
        return f"Does not count: {detail.void}"
    if detail.winner:
        if detail.named:
            return f"won, the admin decided: {detail.named}"
        verb = "won" if detail.is_closed else "leads"
        if detail.margin is not None:
            return f"{verb} by {money(detail.margin)} percentage points"
        alone = sum(1 for pw in detail.players if pw.ret.return_pct is not None) < 2
        return f"{verb}, " + ("the only one with a return" if alone else "the best of those who did enough to win")
    if detail.named:
        return f"No winner, the admin decided: {detail.named}"
    if detail.decided:
        if detail.is_closed and any(pw.lacks for pw in detail.players):
            return "No winner: nobody at the top did enough to win"
        return "Level: no winner" if detail.is_closed else "Level so far"
    if detail.accepts_submissions:
        return f"Waiting for {names(detail.missing)}"
    return f"No result: {names(detail.missing)} did not submit"


def ordinal(n: int) -> str:
    """1st, 2nd, 3rd, 4th, 11th, 21st: a place this week."""
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def plural(count: int, one: str, many: Optional[str] = None) -> str:
    """'1 trade', '3 trades', '0 trades'."""
    return f"{count} {one if count == 1 else (many or one + 's')}"


def file_size(size: int) -> str:
    """'840 KB', '3.2 MB'. Under 1 KB still shows as 1 KB."""
    if size < 1024 * 1024:
        return f"{max(1, round(size / 1024))} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def countdown(close: datetime, now: datetime) -> str:
    """Server-rendered fallback for the live countdown: '2d 14h', '14h 03m', '03m' or 'closed'.

    Two units at most, so the top bar leaves room for the names on a phone.
    static/app.js keeps it ticking with the same format.
    """
    remaining = close - now
    if remaining <= timedelta(0):
        return "closed"
    minutes = int(remaining.total_seconds() // 60)
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    if days:
        return f"{days}d {hours:02d}h"
    if hours:
        return f"{hours}h {mins:02d}m"
    return f"{mins:02d}m"


def player_token(accent_color: str) -> str:
    """Map a player's stored accent to a known design token; never emit raw colours."""
    return accent_color if accent_color in PLAYER_TOKENS else PLAYER_TOKENS[0]


def next_player_token(taken: Sequence[str]) -> str:
    """The identity colour for a new player: the first one nobody has, else the least used."""
    return min(PLAYER_TOKENS, key=lambda token: (list(taken).count(token), PLAYER_TOKENS.index(token)))


def sparkline(values: Sequence[Optional[Decimal]], width: int = 160, height: int = 36, pad: int = 4) -> dict:
    """Geometry for the inline SVG sparkline of weekly return_pct.

    Returns the path data (one sub-path per unbroken run of weeks), the y of the
    zero line, and isolated points (a week with no neighbour to connect to).
    """
    known = [float(v) for v in values if v is not None]
    low, high = min(known + [0.0]), max(known + [0.0])
    if high == low:
        high, low = high + 1.0, low - 1.0
    span = high - low

    def y(value: float) -> float:
        return round(pad + (high - value) / span * (height - 2 * pad), 2)

    count = len(values)
    step = (width - 2 * pad) / (count - 1) if count > 1 else 0.0

    def x(index: int) -> float:
        return round(pad + index * step, 2) if count > 1 else round(width / 2, 2)

    segments: list[list[tuple[float, float]]] = []
    run: list[tuple[float, float]] = []
    for index, value in enumerate(values):
        if value is None:
            if run:
                segments.append(run)
            run = []
        else:
            run.append((x(index), y(float(value))))
    if run:
        segments.append(run)

    path = " ".join(
        "M" + " L".join(f"{px:g} {py:g}" for px, py in segment)
        for segment in segments if len(segment) > 1
    )
    dots = [segment[0] for segment in segments if len(segment) == 1]
    return {"path": path, "zero_y": y(0.0), "dots": dots, "width": width, "height": height, "empty": not known}


# ---------------------------------------------------------------------------
# Chart geometry (redesign 2026-12-20). Drawing only: every value passed in is one the page
# already shows (a trip's net, a player's return), and nothing here becomes a figure on its own.
# ---------------------------------------------------------------------------

def bars(values: Sequence[Optional[Decimal]], width: int = 320, height: int = 120, pad: int = 6) -> dict:
    """Bars above and below a zero line, one per value in order (a trip's net result, say).

    Each bar is a dict with x, y, w, h and its sign class ("pos", "neg" or "zero"), so the
    stylesheet colours it like the figure it stands for. A zero value gets a hairline bar.
    """
    known = [float(v) for v in values if v is not None]
    top = max(known + [0.0])
    bottom = min(known + [0.0])
    if top == bottom:
        top, bottom = 1.0, -1.0
    span = top - bottom
    inner = height - 2 * pad
    zero_y = pad + top / span * inner
    count = len(values)
    slot = (width - 2 * pad) / count if count else 0.0
    bar_w = max(1.0, min(slot * 0.68, width / 9))   # one trip is a bar, not a block across the chart
    out = []
    for index, value in enumerate(values):
        if value is None:
            continue
        v = float(value)
        h = abs(v) / span * inner
        y = zero_y - h if v > 0 else zero_y
        out.append({
            "x": round(pad + index * slot + (slot - bar_w) / 2, 2), "y": round(y, 2),
            "w": round(bar_w, 2), "h": round(max(h, 1.0), 2), "sign": sign_class(value),
        })
    return {"bars": out, "zero_y": round(zero_y, 2), "width": width, "height": height, "empty": not known}


def equity_curve(base: Optional[Decimal], nets: Sequence[Decimal], width: int = 320, height: int = 120,
                 pad: int = 6) -> dict:
    """The account from closed trips: the start, then the level after each trip's net, as a line
    and the area under it. It is the walk app/analysis.py takes for the maximum drawdown."""
    if base is None or not nets:
        return {"line": "", "area": "", "base_y": 0, "width": width, "height": height, "empty": True, "last": None}
    levels = [Decimal(base)]
    for net in nets:
        levels.append(levels[-1] + Decimal(net))
    floats = [float(v) for v in levels]
    high, low = max(floats), min(floats)
    if high == low:
        high, low = high + 1.0, low - 1.0
    span = high - low
    step = (width - 2 * pad) / (len(floats) - 1)

    def y(value: float) -> float:
        return round(pad + (high - value) / span * (height - 2 * pad), 2)

    points = [(round(pad + i * step, 2), y(v)) for i, v in enumerate(floats)]
    line = "M" + " L".join(f"{px:g} {py:g}" for px, py in points)
    area = f"{line} L{points[-1][0]:g} {height} L{points[0][0]:g} {height} Z"
    return {"line": line, "area": area, "base_y": y(floats[0]), "width": width, "height": height,
            "empty": False, "last": sign_class(levels[-1] - levels[0])}


def compare_bars(values: Sequence[Optional[Decimal]], half: float = 100.0) -> list[Optional[dict]]:
    """Side-by-side returns as bars from a centre line: the largest move reaches the edge.
    Gives x and w on a 0..2*half scale for each value (None where there is no value)."""
    known = [abs(float(v)) for v in values if v is not None]
    top = max(known) if known and max(known) > 0 else 1.0
    out: list[Optional[dict]] = []
    for value in values:
        if value is None:
            out.append(None)
            continue
        w = abs(float(value)) / top * half
        out.append({"x": round(half - w if value < 0 else half, 2), "w": round(max(w, 0.8), 2),
                    "sign": sign_class(value)})
    return out


def long_day(value: date) -> str:
    """'Monday Nov 9': the name of a trading day in sentences and headings."""
    return f"{value:%A} {day(value)}"


def iso_day(value: str) -> str:
    """'Mon Nov 9' from a stored '2026-11-09'."""
    return weekday(date.fromisoformat(value))


def iso_stamp(value: str, zone: tzinfo) -> str:
    return local_stamp(datetime.fromisoformat(value), zone)


def clock(value: Optional[datetime], zone: tzinfo) -> str:
    """'18:42' in the battle's timezone, for when a day's pictures came in."""
    if value is None:
        return DASH
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return f"{value.astimezone(zone):%H:%M}"


DAY_MARKS = {
    "submitted": "✓", "updated": "✓", "no_trades": "–", "reading": "…", "check": "…",
    "failed": "!", "missing": "!", "missed": "×", "open": "", "upcoming": "", "rest": "",
}


def day_mark(state: str) -> str:
    """The small glyph beside a day's state. The state is always written out too."""
    return DAY_MARKS.get(state, "")


def challenge_curve(days: Sequence[tuple[Decimal, Optional[Decimal]]], target: Optional[Decimal],
                    width: int = 640, height: int = 200, pad: int = 10) -> dict:
    """A challenge as a picture: the balance after each trading day, the floor it may not reach and
    the target it is after. Placement only; every figure is also in the table under it."""
    points = [Decimal(0), *(balance for balance, _ in days)]
    floors = [floor for _, floor in days if floor is not None]
    marks = [*points, *floors, *([target] if target else [])]
    low, high = min(marks), max(marks)
    span = (high - low) or Decimal(1)
    step = (width - 2 * pad) / max(1, len(points) - 1)

    def x(index: float) -> float:
        return round(pad + index * step, 1)

    def y(value: Decimal) -> float:
        return round(pad + float((high - value) / span) * (height - 2 * pad), 1)

    line = " ".join(f"{'M' if i == 0 else 'L'}{x(i)} {y(v)}" for i, v in enumerate(points))
    path, before = "", None
    for index, (_, floor) in enumerate(days):
        if floor is None:
            before = None
            continue
        path += f"{'M' if before is None else 'L'}{x(index)} {y(floor)} L{x(index + 1)} {y(floor)} "
        before = floor
    return {
        "width": width, "height": height, "line": line, "floor": path.strip(), "zero_y": y(Decimal(0)),
        "target_y": y(target) if target else None, "end": (x(len(points) - 1), y(points[-1])), "left": pad, "right": width - pad,
    }
