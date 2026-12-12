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
