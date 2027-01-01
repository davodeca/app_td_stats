"""What the admin sets from the app instead of on the server, and the record of every change.

One area is one row of `settings` (a dict); DEFAULTS holds what applies until the admin changes
it, so a new option needs no migration. Reading never writes. `log` adds the line that says who
changed what, from what to what, and why; it is never edited or removed. No web here.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import AdminLog, Player, Setting

DEFAULTS: dict[str, dict] = {
    # The weekly market vote (app/voting.py). Days are counted from the Monday the week starts on.
    "market": {
        "on": True,
        "ballot": ["forex", "gold", "indices", "crypto"],
        "opens": -2, "opens_at": "00:00",  # Saturday
        "closes": 0, "closes_at": "09:00",  # Monday
        "ask": "must",  # must (answered before going on) | may (can be put off) | quiet (a line on the page)
        "tie": "first",  # first (the market whose votes were in first) | admin
        "own": {},  # markets the admin added: id -> {"name", "about"}
        "by": "clock",  # who sends the vote: clock (at the times above) | admin (only when the admin sends it)
        "secret": False,  # until it closes, only who has voted is shown, not for what
        "rest": False,  # last week's market is left off the list for a week
        "least": 0,  # fewer votes than this decide nothing: every market counts
        "note": "",  # a line of the admin's, shown with the vote
        "ideas": [],  # markets players asked for: {"name", "by"}
        "since": None,  # the Monday of the first week that is voted on; set when voting starts
    },
    # How the app works for everyone (app/control.py).
    "app": {
        "uploads": "open", "uploads_note": "",  # open | paused, and what players read while it is
        "late_days": 7,  # how long a finished week still takes days
        "corrections": "open",  # open (players, while the week is) | admin
        "breakdown": "friday",  # friday (at New York's close) | always
        "readings": {},  # shared readings a day per reader; what is missing is the server's own limit
        "off": [],  # control.FEATURES players do not have
        "alerts_from": 8, "alerts_to": 22,  # the clock's alerts arrive between these hours
        "look": {},  # style, theme and accent a new device starts with
        "look_all": False,  # the same look on every player's device, whatever they chose
        "closed": False, "closed_note": "",  # nobody but the admin gets in, and what they read meanwhile
        "pictures_max": 0,  # pictures in one upload; 0 is the server's own limit
        "recordings": True,  # screen recordings are taken too
        "readers_off": [],  # the server's own readers that are off
        "alerts_off": [],  # automatic alerts nobody gets (push.KINDS)
        "closing_hours": 6,  # how long before a week closes the last call goes out
        "rank": "return",  # the season table: return | wins
        "needs": {},  # a Monday -> what winning a week takes from that week on (control.NEEDS)
    },
    "launch": {"generation": 1},  # which generation of the app this battle has seen begin (app/launch.py)
    # Films that came with the app and were deleted, so a restart does not bring them back; and the music of
    # the films that do not play what they came with (films.sound_of).
    "intro": {"gone": [], "sound": {}},
    # Per week, by its Monday: why it does not count; until when it takes late days; who won it by the admin's
    # word; and the points the admin added or took, per player. `shown_from` is the Monday of the first week the app
    # shows: that is week 1, and the ones before it stay in the database (control.Rules.shown). `starts` are balances
    # the shown weeks begin with by the admin's word, per player, where the last hidden week would say otherwise.
    "weeks": {"void": {}, "open": {}, "winner": {}, "points": {}, "shown_from": None, "starts": {}},
    # Per player, by id: the parts of the app they do not have (control.PARTS), and the weeks they sit out, as
    # [first Monday, Monday they are back or null].
    "people": {"off": {}, "out": {}},
    # How the admin uses the app (control.MODES), and whether the Admin tab shows.
    "admin": {"mode": "admin", "tab": True},
}


def read(db: Session, key: str) -> dict:
    row = db.get(Setting, key)
    return {**DEFAULTS.get(key, {}), **(row.value if row is not None else {})}


def write(db: Session, key: str, values: Mapping[str, Any]) -> dict:
    """Store what differs from the defaults. The caller commits (and logs)."""
    standard = DEFAULTS.get(key, {})
    now = {**read(db, key), **values}
    kept = {name: value for name, value in now.items() if name not in standard or value != standard[name]}
    row = db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=kept))
    else:
        row.value = kept
    db.flush()
    return now


def log(db: Session, by: Optional[Player], area: str, what: str, before: Optional[dict] = None,
        after: Optional[dict] = None, reason: str = "") -> AdminLog:
    """One line of the record. The caller commits it together with the change itself."""
    line = AdminLog(by_id=by.id if by is not None else None, by_name=by.name if by is not None else "The app",
                    area=area, what=what[:300], before=before, after=after, reason=" ".join(reason.split())[:300])
    db.add(line)
    return line


def history(db: Session, area: str = "", limit: int = 100) -> list[AdminLog]:
    rows = select(AdminLog).order_by(AdminLog.id.desc()).limit(limit)
    return list(db.scalars(rows.where(AdminLog.area == area) if area else rows))


def lower_first(words: str) -> str:
    """For the middle of a sentence: "Prop firm" becomes "prop firm", while "AI" and "I" stay."""
    return words[:1].lower() + words[1:] if words[1:2].islower() else words
