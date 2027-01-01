"""What the admin decides about the app itself, beyond players and the market vote.

Five areas of `settings` (app/options.py), read together once per page into `Rules`:

- app: whether the app and its uploads are open, what an upload may hold, how long a finished week
  still takes late days, who corrects saved orders, what winning a week takes, when the breakdown
  opens, which parts of the app players have, which alerts go out and when, which readers read, and
  the look devices start with or all have
- notice: one message shown on top of every page until it is closed or runs out
- paused: players who cannot send anything for now, each with the reason they read
- weeks: weeks that do not count, finished weeks opened again for late days, winners the admin
  named, and points added or taken
- people: parts of the app one player does not have

Every change is a line in admin_log, with what it was before, so a change to `app` can be undone.
No web here: control_pages.py asks.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import options
from .models import AdminLog, Battle, Player, Season, Setting

# Parts of the app players can be without: key -> (name, what goes). The admin always has them all.
FEATURES: dict[str, tuple[str, str]] = {
    "challenge": ("Prop firm challenges", "The Challenge tab, the firm search and the comparisons."),
    "reviews": ("AI reviews", "Asking for a written review of a week or a breakdown. Ones already written stay."),
    "pictures": ("Picture library", "The page with every picture a player sent."),
    "desk": ("Desk", "The board of widgets, and the command line in LARP."),
    "feedback": ("Feedback", "Sending you feedback from the app."),
}
# What one player can be without: the same parts, and the vote.
PARTS: dict[str, tuple[str, str]] = {**FEATURES, "vote": ("Market vote", "A say in which market counts.")}
# What winning a week takes. A change holds from the week it is made in, so finished weeks keep their winners.
NEEDS = {"trades": 0, "days": 0, "missing": "nobody"}
MISSING = {"nobody": "Nobody wins it", "rest": "The best of the others wins"}
RANK = {"return": "Total return", "wins": "Weeks won"}
CLOSING_HOURS = {3: "Three hours", 6: "Six hours", 9: "Nine hours", 12: "Twelve hours"}
# The alerts that go out by themselves (app/push.py says when).
ALERTS = {"closing": "Week closing soon", "overtaken": "You were overtaken", "submitted": "Someone submitted",
          "results": "Week results", "market": "Market vote"}
MAX_PICTURES = 12  # in one upload: more would not fit the free server's memory
MAX_TRADES, MAX_DAYS = 50, 5
MAX_POINTS = Decimal("100")
CORRECTIONS = {"open": "Players, while the week is open", "admin": "Only you"}
BREAKDOWN = {"friday": "Friday, when New York closes", "always": "Any time"}
LATE_DAYS = {7: "A week", 3: "Three days", 1: "One day", 0: "Not at all"}
TONES = {"note": "Note", "warn": "Important"}
LOOK_KEYS = ("style", "theme", "accent")
READERS = {"gemini": "Gemini", "groq": "Groq"}
# How the admin uses the app: key -> (name, what it means).
MODES = {
    "admin": ("Admin", "You play, and you run the battle."),
    "player": ("Player", "The app exactly as your friends have it. What you send counts. Your admin pages wait here."),
    "spectator": ("Spectator", "You run the battle and watch. You are off the scoreboard and out of the vote, and nothing of yours is deleted."),
}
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
    people: Mapping[str, Any] = field(default_factory=lambda: options.DEFAULTS["people"])
    admin: Mapping[str, Any] = field(default_factory=lambda: options.DEFAULTS["admin"])

    def has(self, feature: str, player_id: Optional[int] = None) -> bool:
        """Whether players have this part of the app; for one player, whether that player does."""
        return feature not in self.app["off"] and feature not in self.people["off"].get(str(player_id), ())

    def sits_out(self, player_id: int, week_start: date) -> bool:
        """Whether a player rests in this week: in the battle, but on no scoreboard and without a vote."""
        day = week_start.isoformat()
        return any(first <= day and (back is None or day < back) for first, back in self.people["out"].get(str(player_id), ()))

    def winner(self, week_start: date) -> Optional[Mapping[str, Any]]:
        """Who won a week by the admin's word: {"player": id, or 0 for nobody, "reason"}."""
        return self.weeks["winner"].get(week_start.isoformat())

    def points(self, week_start: date, player_id: int) -> tuple[Decimal, str]:
        """Points the admin added to a player's return in a week, or took from it, and why."""
        given = self.weeks["points"].get(week_start.isoformat(), {}).get(str(player_id))
        return (Decimal(given["points"]), given["reason"]) if given else (Decimal(0), "")

    def needs(self, week_start: date) -> dict[str, Any]:
        """What winning this week takes: the last rule made in it or before it."""
        since = max((key for key in self.app["needs"] if key <= week_start.isoformat()), default="")
        return {**NEEDS, **self.app["needs"].get(since, {})}

    @property
    def first(self) -> Optional[date]:
        """The Monday of the first week the app shows, when the ones before it are put away."""
        kept = self.weeks.get("shown_from")
        return date.fromisoformat(kept) if kept else None

    def shown(self, week_start: date) -> bool:
        return self.first is None or week_start >= self.first

    def start(self, player_id: int) -> Optional[Decimal]:
        """The balance the admin says a player begins the shown weeks with."""
        kept = self.weeks.get("starts", {}).get(str(player_id)) if self.first else None
        return Decimal(kept) if kept else None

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
    keys = ("app", "notice", "paused", "weeks", "people", "admin")
    kept = {row.key: row.value for row in db.scalars(select(Setting).where(Setting.key.in_(keys)))}
    return Rules(**{key: {**options.DEFAULTS.get(key, {}), **kept.get(key, {})} for key in keys})


def clean(text: str, most: int) -> str:
    """One line of typed text. A zero character, which the database refuses, is left out."""
    return " ".join(text.replace("\0", "").split())[:most]


# ---------------------------------------------------------------------------
# The app
# ---------------------------------------------------------------------------

def set_app(db: Session, admin: Player, values: Mapping[str, Any], looks: Mapping[str, tuple[str, ...]],
            undoing: bool = False) -> dict:
    """Change how the app works. `looks` are the words the appearance knows, per key."""
    old = options.read(db, "app")
    new = {**old, **values}
    if new["uploads"] not in ("open", "paused") or new["corrections"] not in CORRECTIONS or new["breakdown"] not in BREAKDOWN \
            or new["late_days"] not in LATE_DAYS or new["rank"] not in RANK or new["closing_hours"] not in CLOSING_HOURS:
        raise ControlError("That choice is not on the list.")
    new["uploads_note"] = clean(new["uploads_note"], MAX_REASON)
    new["closed_note"] = clean(new["closed_note"], MAX_REASON)
    new["off"] = [key for key in FEATURES if key in set(new["off"])]
    new["alerts_off"] = [key for key in ALERTS if key in set(new["alerts_off"])]
    new["readers_off"] = [key for key in READERS if key in set(new["readers_off"])]
    if not 0 <= new["pictures_max"] <= MAX_PICTURES:
        raise ControlError(f"One upload takes 1 to {MAX_PICTURES} pictures.")
    for need in new["needs"].values():
        if not (0 <= need["trades"] <= MAX_TRADES and 0 <= need["days"] <= MAX_DAYS and need["missing"] in MISSING):
            raise ControlError(f"A win can take up to {MAX_TRADES} trades on up to {MAX_DAYS} days.")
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
    options.log(db, admin, "app", ("Undone. " if undoing else "") + "; ".join(_said(changed, old)),
                {key: old[key] for key in changed}, changed)
    db.commit()
    return new


def undoable(line: AdminLog) -> bool:
    """Whether a line of the record is a change of the options here, which can be put back as it was."""
    keys = set(line.before or {})
    return line.area == "app" and bool(keys) and keys == set(line.after or {}) and keys <= set(options.DEFAULTS["app"])


def undo(db: Session, admin: Player, line_id: int, looks: Mapping[str, tuple[str, ...]]) -> str:
    """Put the options of one line back to what they were before it, unless they moved on since."""
    line = db.get(AdminLog, line_id) if 0 < line_id < 2 ** 31 else None
    if line is None or not undoable(line):
        raise ControlError("That line of the record cannot be undone.")
    now = rules(db).app
    if any(now[key] != value for key, value in line.after.items()):
        raise ControlError("It was changed again since, so there is nothing to undo.")
    set_app(db, admin, line.before, looks, undoing=True)
    return line.what


def set_needs(db: Session, admin: Player, week_start: date, trades: int, days: int, missing: str,
              looks: Mapping[str, tuple[str, ...]]) -> dict:
    """What winning a week takes, from this week on. Weeks before it keep the rule they had."""
    known = dict(options.read(db, "app")["needs"])
    known[week_start.isoformat()] = {"trades": trades, "days": days, "missing": missing}
    if all(rule == NEEDS for rule in known.values()):
        known = {}
    return set_app(db, admin, {"needs": known}, looks)


def _said(changed: Mapping[str, Any], old: Mapping[str, Any]) -> list[str]:
    out = []
    if "closed" in changed:
        out.append("The app is closed to players" if changed["closed"] else "The app is open again")
    if "recordings" in changed:
        out.append("Recordings are taken" if changed["recordings"] else "No recordings, only pictures")
    if "pictures_max" in changed:
        out.append(f"Pictures in one upload: {changed['pictures_max'] or 'as many as the server allows'}")
    if "readers_off" in changed:
        out += _moved(changed["readers_off"], old["readers_off"], READERS, "reads for everyone")
    if "alerts_off" in changed:
        out += _moved(changed["alerts_off"], old["alerts_off"],
                      {key: f"The alert {name[:1].lower()}{name[1:]}" for key, name in ALERTS.items()}, "goes out")
    if "closing_hours" in changed:
        out.append(f"Last call before a week closes: {CLOSING_HOURS[changed['closing_hours']].lower()}")
    if "rank" in changed:
        out.append(f"The season table goes by {RANK[changed['rank']].lower()}")
    if "needs" in changed:
        latest = {**NEEDS, **(changed["needs"][max(changed["needs"])] if changed["needs"] else {})}
        out.append(f"Winning a week takes {needs_words(latest)}")
    if "look_all" in changed:
        out.append("Every player has the same look" if changed["look_all"] else "Players choose their own look")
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
    if "closed_note" in changed:
        out.append("A new note for the closed app")
    return out or ["A new note for paused uploads"]


def _moved(now: list[str], before: list[str], names: Mapping[str, str], does: str) -> list[str]:
    """"Gemini is off", "Groq reads for everyone": what left or joined a list of things that are off."""
    return ([f"{names[key]} is off" for key in now if key not in before]
            + [f"{names[key]} {does} again" for key in before if key not in now])


def needs_words(need: Mapping[str, Any]) -> str:
    """"5 trades on 3 days; if someone never sends, the best of the others wins"."""
    parts = [f"{need[key]} {key if need[key] != 1 else key[:-1]}" for key in ("trades", "days") if need[key]]
    words = " on ".join(parts) or "the best return"
    return words + ("; if someone never sends, the best of the others wins" if need["missing"] == "rest" else "")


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
    text = clean(text, 10 * MAX_NOTICE)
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
    return {name: dict(kept) if isinstance(kept, dict) else kept for name, kept in options.read(db, "weeks").items()}


def put_away(db: Session, admin: Optional[Player], first: Optional[date], weeks: int) -> None:
    """Make `first` week 1: the `weeks` before it leave every page but stay in the database, where new trades
    are still paired with them and a picture sent twice is still known. None shows every week again."""
    kept = _weeks(db)
    before = kept["shown_from"]
    after = first.isoformat() if first else None
    if after == before:
        raise ControlError("That is how it is already.")
    options.write(db, "weeks", {**kept, "shown_from": after, "starts": {}})
    options.log(db, admin, "weeks", f"Week 1 is the week of {first:%d %b}. {weeks} earlier {'week is' if weeks == 1 else 'weeks are'} kept, not shown"
                if first else "Every week is shown again", {"shown_from": before}, {"shown_from": after})
    db.commit()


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


def name_winner(db: Session, admin: Player, week_start: date, number: int, winner: Optional[Player], reason: str) -> None:
    """The admin's word on a week that is over: this player won it, or nobody did. The returns stay."""
    reason = clean(reason, MAX_REASON)
    if not reason:
        raise ControlError("Say why. Everyone can read it.")
    weeks, key = _weeks(db), week_start.isoformat()
    if key in weeks["void"]:
        raise ControlError(f"Week {number} does not count. Count it again first.")
    before = weeks["winner"].get(key)
    weeks["winner"][key] = {"player": winner.id if winner else 0, "reason": reason}
    options.write(db, "weeks", weeks)
    options.log(db, admin, "weeks", f"{winner.name if winner else 'Nobody'} won week {number}, by your word",
                {"winner": before}, {"winner": weeks["winner"][key]}, reason)
    db.commit()


def unname_winner(db: Session, admin: Player, week_start: date, number: int) -> None:
    weeks = _weeks(db)
    before = weeks["winner"].pop(week_start.isoformat(), None)
    if before is None:
        raise ControlError(f"Week {number} already goes by the scores.")
    options.write(db, "weeks", weeks)
    options.log(db, admin, "weeks", f"Week {number} goes by the scores again", {"winner": before})
    db.commit()


def give_points(db: Session, admin: Player, week_start: date, number: int, player: Player, typed: Optional[Decimal], reason: str) -> Decimal:
    """Add points to one player's return in a week, or take some. None takes earlier ones back."""
    weeks, key, who = _weeks(db), week_start.isoformat(), str(player.id)
    given = dict(weeks["points"].get(key, {}))
    before = given.pop(who, None)
    if typed is None:
        if before is None:
            raise ControlError(f"{player.name} has no points from you in week {number}.")
        value = Decimal(0)
    else:
        value, reason = typed.quantize(Decimal("0.01")), clean(reason, MAX_REASON)
        if not value or abs(value) > MAX_POINTS:
            raise ControlError(f"Type points like 1.5 or \u22122, up to {MAX_POINTS}.")
        if not reason:
            raise ControlError("Say why. Everyone can read it.")
        given[who] = {"points": str(value), "reason": reason}
    weeks["points"][key] = given
    if not given:
        del weeks["points"][key]
    options.write(db, "weeks", weeks)
    what = (f"{player.name} gets {value} points in week {number}" if value > 0 else
            f"{player.name} loses {-value} points in week {number}" if value else
            f"{player.name}'s points in week {number} are taken back")
    options.log(db, admin, "weeks", what, {"player": player.id, "points": before}, {"points": given.get(who)}, reason if value else "")
    db.commit()
    return value


# ---------------------------------------------------------------------------
# The admin's own place, and who sits out
# ---------------------------------------------------------------------------

def _rest(db: Session, player: Player, week_start: date, rests: bool) -> bool:
    """Start or end a rest in this week. False when that is how it is already. The caller logs and commits."""
    people = options.read(db, "people")
    spans = [list(span) for span in people["out"].get(str(player.id), [])]
    resting = bool(spans) and spans[-1][1] is None
    if rests == resting:
        return False
    day = week_start.isoformat()
    if rests:
        spans.append([day, None])
    elif spans[-1][0] >= day:
        spans.pop()  # back in the same week: as if they never left
    else:
        spans[-1][1] = day
    out = {**people["out"], str(player.id): spans}
    options.write(db, "people", {"out": {key: value for key, value in out.items() if value}})
    return True


def sit_out(db: Session, admin: Player, player: Player, week_start: date, number: int) -> None:
    """They keep their sign-in, their pages and everything they sent, but no week is between them and the others until they are back."""
    if player.is_admin:
        raise ControlError("For yourself, pick Spectator on the Admin page.")
    if not _rest(db, player, week_start, True):
        raise ControlError(f"{player.name} sits out already.")
    options.log(db, admin, "players", f"{player.name} sits out from week {number}", None, {"player": player.id})
    db.commit()


def play_again(db: Session, admin: Player, player: Player, week_start: date, number: int) -> None:
    if player.is_admin or not _rest(db, player, week_start, False):
        raise ControlError(f"{player.name} plays already.")
    options.log(db, admin, "players", f"{player.name} plays again from week {number}", {"player": player.id})
    db.commit()


def set_mode(db: Session, admin: Player, mode: str, week_start: date, number: int) -> bool:
    """Admin, Player or Spectator. Only Spectator changes a score: it takes the admin out of this week and the next ones."""
    if mode not in MODES:
        raise ControlError("That choice is not on the list.")
    before = options.read(db, "admin")["mode"]
    if mode == before:
        return False
    options.write(db, "admin", {"mode": mode})
    _rest(db, admin, week_start, mode == "spectator")
    what = {"admin": "plays and runs the battle", "player": "uses the app as a player", "spectator": f"only watches from week {number}"}
    options.log(db, admin, "app", f"{admin.name} {what[mode]}", {"mode": before}, {"mode": mode})
    db.commit()
    return True


def show_tab(db: Session, on: bool) -> bool:
    """Whether the admin has the Admin tab. Without it the page is still a row under You."""
    if options.read(db, "admin")["tab"] == on:
        return False
    options.write(db, "admin", {"tab": on})
    db.commit()
    return True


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


def set_part(db: Session, admin: Player, player: Player, part: str, on: bool) -> bool:
    """Give one player a part of the app, or take it away. What is off for everyone stays off."""
    if part not in PARTS:
        raise ControlError("That choice is not on the list.")
    if player.is_admin:
        raise ControlError("You always have every part.")
    off = dict(options.read(db, "people")["off"])
    before = set(off.get(str(player.id), ()))
    after = before - {part} if on else before | {part}
    if after == before:
        return False
    off[str(player.id)] = [key for key in PARTS if key in after]
    options.write(db, "people", {"off": {key: parts for key, parts in off.items() if parts}})
    name = options.lower_first(PARTS[part][0])
    options.log(db, admin, "players", f"{player.name} has {name} again" if on else f"{player.name} is without {name}",
                {"player": player.id, "part": part}, {"on": on})
    db.commit()
    return True


def forget_player(db: Session, player_id: int) -> None:
    """A deleted player leaves the admin's decisions too. The caller commits."""
    who = str(player_id)
    if (row := db.get(Setting, "paused")) is not None:
        row.value = {key: value for key, value in row.value.items() if key != who}
    if (row := db.get(Setting, "people")) is not None:
        row.value = {part: {key: value for key, value in row.value.get(part, {}).items() if key != who} for part in ("off", "out")}
    weeks = _weeks(db)
    weeks["winner"] = {key: named for key, named in weeks["winner"].items() if named["player"] != player_id}
    weeks["points"] = {key: kept for key, given in weeks["points"].items()
                       if (kept := {pid: value for pid, value in given.items() if pid != who})}
    weeks["starts"] = {pid: value for pid, value in weeks["starts"].items() if pid != who}
    options.write(db, "weeks", weeks)


def set_start(db: Session, admin: Player, player: Player, typed: Decimal, reason: str, now: Optional[Decimal] = None) -> Decimal:
    """The balance a player started the season with. Their first week's return follows it.

    `now` is what the first shown week begins with when earlier ones are put away: then the new balance
    holds from that week, and what those weeks were counted from stays as it was."""
    try:
        value = typed.quantize(Decimal("0.01"))
    except InvalidOperation as exc:
        raise ControlError("Type the balance as a number, for example 50000.") from exc
    if not Decimal("1") <= value <= Decimal("1000000000"):
        raise ControlError("Type the balance as a number, for example 50000.")
    reason = clean(reason, MAX_REASON)
    if not reason:
        raise ControlError("Say why the starting balance changes. It moves their first week's return.")
    before = Decimal(player.start_equity) if now is None else now
    if value == before:
        raise ControlError("That is already their starting balance.")
    if now is None:
        player.start_equity = value
    else:
        weeks = _weeks(db)
        weeks["starts"][str(player.id)] = str(value)
        options.write(db, "weeks", weeks)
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
