"""What the admin decides about the app itself, beyond players and the market vote.

Four areas of `settings` (app/options.py), read together once per page into `Rules`:

- app: whether uploads are open, how long a finished week still takes late days, who corrects saved
  orders, when the breakdown opens, which parts of the app players have, the hours alerts may
  arrive, and the look a new device starts with
- notice: one message shown on top of every page until it is closed or runs out
- paused: players who cannot send anything for now, each with the reason they read
- weeks: weeks that do not count, and finished weeks opened again for late days

Every change is a line in admin_log, with what it was before. No web here: control_pages.py asks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import options
from .models import Battle, Player, Season, Setting

# Parts of the app players can be without: key -> (name, what goes). The admin always has them all.
FEATURES: dict[str, tuple[str, str]] = {
    "challenge": ("Prop firm challenges", "The Challenge tab, the firm search and the comparisons."),
    "reviews": ("AI reviews", "Asking for a written review of a week or a breakdown. Ones already written stay."),
    "pictures": ("Picture library", "The page with every picture a player sent."),
    "desk": ("Desk", "The board of widgets, and the command line in LARP."),
    "feedback": ("Feedback", "Sending you feedback from the app."),
}
CORRECTIONS = {"open": "Players, while the week is open", "admin": "Only you"}
BREAKDOWN = {"friday": "Friday, when New York closes", "always": "Any time"}
LATE_DAYS = {7: "A week", 3: "Three days", 1: "One day", 0: "Not at all"}
TONES = {"note": "Note", "warn": "Important"}
LOOK_KEYS = ("style", "theme", "accent")
MAX_NOTICE = 280
MAX_REASON = 200
MAX_NAME = 40
MAX_READINGS = 5000


class ControlError(ValueError):
    """Something the admin can fix; the message says how."""


@dataclass(frozen=True)
class Rules:
    """The admin's decisions as a page needs them. The defaults are how the app always worked."""
    app: Mapping[str, Any] = field(default_factory=lambda: options.DEFAULTS["app"])
    notice: Mapping[str, Any] = field(default_factory=dict)
    paused: Mapping[str, str] = field(default_factory=dict)  # player id (as text) -> the reason
    weeks: Mapping[str, Any] = field(default_factory=lambda: options.DEFAULTS["weeks"])

    def has(self, feature: str) -> bool:
        return feature not in self.app["off"]

    def upload_stop(self, player_id: int) -> str:
        """Why this player cannot send anything right now, or nothing when they can."""
        if str(player_id) in self.paused:
            return self.paused[str(player_id)] or "The admin has paused your uploads."
        if self.app["uploads"] == "paused":
            return self.app["uploads_note"] or "Uploads are paused for everyone. The admin will open them again."
        return ""

    def void(self, week_start: date) -> str:
        """Why a week does not count, or nothing when it does."""
        return self.weeks["void"].get(week_start.isoformat(), "")

    def own_time(self, week_start: date) -> Optional[datetime]:
        """The time the admin gave this one week for its late days."""
        own = self.weeks["open"].get(week_start.isoformat())
        return datetime.fromisoformat(own) if own else None

    def late(self, week_start: date, close: datetime, now: datetime, last: bool) -> bool:
        """Whether a week that is over still takes days: last week by the general rule, any week by its own time."""
        own = self.own_time(week_start)
        if own is not None and now < own:
            return True
        days = int(self.app["late_days"])
        return last and (days >= 7 or now < close + timedelta(days=days))

    def banner(self, now: datetime, seen: str = "") -> Optional[dict]:
        """The message on top of the pages, unless this device closed it or its time is up."""
        if not self.notice.get("text") or seen == str(self.notice.get("id")):
            return None
        until = self.notice.get("until")
        return None if until and now >= datetime.fromisoformat(until) else dict(self.notice)

    @property
    def look(self) -> dict[str, str]:
        return {key: value for key, value in self.app["look"].items() if value}


def rules(db: Session) -> Rules:
    keys = ("app", "notice", "paused", "weeks")
    kept = {row.key: row.value for row in db.scalars(select(Setting).where(Setting.key.in_(keys)))}
    return Rules(**{key: {**options.DEFAULTS.get(key, {}), **kept.get(key, {})} for key in keys})


def clean(text: str, most: int) -> str:
    return " ".join(text.split())[:most]


# ---------------------------------------------------------------------------
# The app
# ---------------------------------------------------------------------------

def set_app(db: Session, admin: Player, values: Mapping[str, Any], looks: Mapping[str, tuple[str, ...]]) -> dict:
    """Change how the app works. `looks` are the words the appearance knows, per key."""
    old = options.read(db, "app")
    new = {**old, **values}
    if new["uploads"] not in ("open", "paused") or new["corrections"] not in CORRECTIONS or new["breakdown"] not in BREAKDOWN \
            or new["late_days"] not in LATE_DAYS:
        raise ControlError("That choice is not on the list.")
    new["uploads_note"] = clean(new["uploads_note"], MAX_REASON)
    new["off"] = [key for key in FEATURES if key in set(new["off"])]
    if any(not 0 <= number <= MAX_READINGS for number in new["readings"].values()):
        raise ControlError(f"Readings a day go from 0 to {MAX_READINGS}.")
    new["look"] = {key: value for key in LOOK_KEYS if (value := new["look"].get(key)) in looks[key]}
    first, last = new["alerts_from"], new["alerts_to"]
    if not (0 <= first < last <= 24):
        raise ControlError("Alerts need a first hour before the last one.")
    changed = {key: new[key] for key in options.DEFAULTS["app"] if new[key] != old[key]}
    if not changed:
        return old
    options.write(db, "app", changed)
    options.log(db, admin, "app", "; ".join(_said(changed)), {key: old[key] for key in changed}, changed)
    db.commit()
    return new


def _said(changed: Mapping[str, Any]) -> list[str]:
    out = []
    if "uploads" in changed:
        out.append("Uploads are paused" if changed["uploads"] == "paused" else "Uploads are open")
    if "late_days" in changed:
        out.append(f"Late days: {LATE_DAYS[changed['late_days']].lower()}")
    if "corrections" in changed:
        out.append(f"Corrections: {CORRECTIONS[changed['corrections']].lower()}")
    if "breakdown" in changed:
        out.append(f"The breakdown opens: {BREAKDOWN[changed['breakdown']].lower()}")
    if "readings" in changed:
        out.append("Shared readings a day: " + (", ".join(f"{name} {number}" for name, number in sorted(changed["readings"].items()))
                                                or "the server's own limits"))
    if "off" in changed:
        out.append("Off for players: " + (", ".join(options.lower_first(FEATURES[key][0]) for key in changed["off"]) or "nothing"))
    if {"alerts_from", "alerts_to"} & set(changed):
        out.append("New hours for alerts")
    if "look" in changed:
        out.append("A new starting look")
    return out or ["A new note for paused uploads"]


def rename(db: Session, admin: Player, battle: Battle, season: Season, battle_name: str, season_name: str) -> bool:
    battle_name, season_name = clean(battle_name, 200), clean(season_name, 200)
    if not battle_name or not season_name:
        raise ControlError("Both need a name.")
    if len(battle_name) > MAX_NAME or len(season_name) > MAX_NAME:
        raise ControlError(f"Keep each name to {MAX_NAME} characters.")
    before = {"battle": battle.name, "season": season.name}
    after = {"battle": battle_name, "season": season_name}
    if before == after:
        return False
    battle.name, season.name = battle_name, season_name
    options.log(db, admin, "app", f"The battle is called {battle_name}, the season {season_name}", before, after)
    db.commit()
    return True


# ---------------------------------------------------------------------------
# The message on top of the pages
# ---------------------------------------------------------------------------

def post_notice(db: Session, admin: Player, text: str, tone: str, until: Optional[datetime], now: datetime) -> dict:
    text = " ".join(text.split())
    if not text:
        raise ControlError("Write the message first.")
    if len(text) > MAX_NOTICE:
        raise ControlError(f"Keep the message to {MAX_NOTICE} characters.")
    if tone not in TONES:
        raise ControlError("That choice is not on the list.")
    if until is not None and until <= now:
        raise ControlError("Pick an end that is still to come.")
    number = int(options.read(db, "notice").get("id") or 0) + 1  # a new message shows again to everyone who closed the last one
    notice = {"id": number, "text": text, "tone": tone, "by": admin.name,
              "until": until.astimezone(timezone.utc).isoformat() if until else ""}
    options.write(db, "notice", notice)
    options.log(db, admin, "app", f"Message to everyone: {text}", None, notice)
    db.commit()
    return notice


def end_notice(db: Session, admin: Player) -> None:
    old = options.read(db, "notice")
    if not old.get("text"):
        raise ControlError("There is no message up.")
    options.write(db, "notice", {"text": ""})
    options.log(db, admin, "app", "The message to everyone is taken down", {"text": old["text"]})
    db.commit()


# ---------------------------------------------------------------------------
# Weeks
# ---------------------------------------------------------------------------

def _weeks(db: Session) -> dict:
    kept = options.read(db, "weeks")
    return {"void": dict(kept["void"]), "open": dict(kept["open"])}


def void_week(db: Session, admin: Player, week_start: date, number: int, reason: str) -> None:
    """The week stays with everything in it, but gives no return, no win and no place."""
    reason = clean(reason, MAX_REASON)
    if not reason:
        raise ControlError("Say why the week does not count. Everyone can read it.")
    weeks, key = _weeks(db), week_start.isoformat()
    before = weeks["void"].get(key)
    weeks["void"][key] = reason
    options.write(db, "weeks", weeks)
    options.log(db, admin, "weeks", f"Week {number} does not count", {"void": before}, {"void": reason}, reason)
    db.commit()


def count_week(db: Session, admin: Player, week_start: date, number: int) -> None:
    weeks = _weeks(db)
    before = weeks["void"].pop(week_start.isoformat(), None)
    if before is None:
        raise ControlError(f"Week {number} already counts.")
    options.write(db, "weeks", weeks)
    options.log(db, admin, "weeks", f"Week {number} counts again", {"void": before})
    db.commit()


def open_week(db: Session, admin: Player, week_start: date, number: int, until: datetime, now: datetime) -> None:
    """Take late days for a week that is over, until a time of its own."""
    if until <= now:
        raise ControlError("Pick a time that is still to come.")
    if until > now + timedelta(days=60):
        raise ControlError("Pick a time within two months.")
    weeks, key = _weeks(db), week_start.isoformat()
    before = weeks["open"].get(key)
    weeks["open"][key] = until.astimezone(timezone.utc).isoformat()
    options.write(db, "weeks", weeks)
    options.log(db, admin, "weeks", f"Week {number} takes late days until {until:%A} {until.day} {until:%B} {until:%H:%M}",
                {"open": before}, {"open": weeks["open"][key]})
    db.commit()


def shut_week(db: Session, admin: Player, week_start: date, number: int) -> None:
    weeks = _weeks(db)
    if weeks["open"].pop(week_start.isoformat(), None) is None:
        raise ControlError(f"Week {number} has no time of its own.")
    options.write(db, "weeks", weeks)
    options.log(db, admin, "weeks", f"Week {number} takes late days by the general rule again")
    db.commit()


# ---------------------------------------------------------------------------
# One player
# ---------------------------------------------------------------------------

def pause_player(db: Session, admin: Player, player: Player, reason: str) -> None:
    """They keep every page, but nothing they send is taken until this is lifted."""
    if player.is_admin:
        raise ControlError("Your own uploads cannot be paused.")
    paused, reason = options.read(db, "paused"), clean(reason, MAX_REASON)
    options.write(db, "paused", {**paused, str(player.id): reason})
    options.log(db, admin, "players", f"{player.name}'s uploads are paused", None, {"player": player.id}, reason)
    db.commit()


def resume_player(db: Session, admin: Player, player: Player) -> None:
    row = db.get(Setting, "paused")
    if row is None or str(player.id) not in row.value:
        raise ControlError(f"{player.name}'s uploads are not paused.")
    row.value = {key: value for key, value in row.value.items() if key != str(player.id)}
    options.log(db, admin, "players", f"{player.name} can send again", {"player": player.id})
    db.commit()


def set_start(db: Session, admin: Player, player: Player, typed: Decimal, reason: str) -> Decimal:
    """The balance a player started the season with. Their first week's return follows it."""
    try:
        value = typed.quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ControlError("Type the balance as a number, for example 50000.") from exc
    if not Decimal("1") <= value <= Decimal("1000000000"):
        raise ControlError("Type the balance as a number, for example 50000.")
    reason = clean(reason, MAX_REASON)
    if not reason:
        raise ControlError("Say why the starting balance changes. It moves their first week's return.")
    before = Decimal(player.start_equity)
    if value == before:
        raise ControlError("That is already their starting balance.")
    player.start_equity = value
    options.log(db, admin, "players", f"{player.name}'s starting balance is {value:,.2f}, not {before:,.2f}",
                {"player": player.id, "start_equity": str(before)}, {"start_equity": str(value)}, reason)
    db.commit()
    return before


def set_colour(db: Session, admin: Player, player: Player, token: str, tokens: tuple[str, ...]) -> None:
    if token not in tokens:
        raise ControlError("That colour is not on the list.")
    if token == player.accent_color:
        return
    options.log(db, admin, "players", f"{player.name} has a new colour", {"player": player.id, "colour": player.accent_color},
                {"colour": token})
    player.accent_color = token
    db.commit()
