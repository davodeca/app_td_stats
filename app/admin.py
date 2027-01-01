"""What the admin can do: add, rename and remove players, make someone view only,
delete a player for good, hand out passcodes, download a backup and clear the
season's weeks.

No web imports: main.py's /admin routes call these.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session

from . import auth, control, options, present
from .db import Base
from .models import (
    Capture, Challenge, DayRecord, Extraction, Feedback, Insight, Participant, Player, PlayerKey, Review,
    MarketVote, MarketWeek, SignIn, StoredPicture, Submission, Trade, TradeChange, UnfilledOrder, Week, WidgetKey,
)
from .services import Context, monday_of, today
from .storage import Storage, StorageError

NAME_MAX = 40
RESET_WORD = "RESET"


class AdminError(ValueError):
    """A request the admin can fix (an empty name, a duplicate): the message says how."""


@dataclass
class PlayerRow:
    player: Player
    span: Optional[Participant]
    playing: bool  # still in the battle
    viewing: bool  # view only: signs in and watches, takes no part
    devices: int  # signed-in devices
    last_seen: Optional[datetime]
    joined_week: Optional[int]  # week number they joined in; None: from the start
    left_week: Optional[int]  # week number of the first week they were out
    resting: bool = False  # in the battle, but sitting this week out


def week_number_of(ctx: Context, day: Optional[date]) -> Optional[int]:
    """None too for a day before the first week the app shows."""
    number = ctx.number_on(day) if day is not None else 0
    return number if number > 0 else None


def roster(db: Session, ctx: Context) -> list[PlayerRow]:
    devices = dict(db.execute(
        select(SignIn.player_id, func.count()).where(SignIn.expires_at > datetime.now(timezone.utc))
        .group_by(SignIn.player_id)
    ).all())
    seen = dict(db.execute(select(SignIn.player_id, func.max(SignIn.last_seen_at)).group_by(SignIn.player_id)).all())
    this_week = monday_of(today())
    rows = []
    for player in ctx.players:
        span = ctx.spans.get(player.id)
        left = span.left_on if span else None
        joined = span.joined_on if span else None
        rows.append(PlayerRow(
            player=player, span=span, playing=left is None or this_week < left, viewing=bool(player.view_only),
            devices=devices.get(player.id, 0), last_seen=seen.get(player.id),
            joined_week=week_number_of(ctx, joined) if joined and joined > ctx.first else None,
            left_week=week_number_of(ctx, left), resting=ctx.rules.sits_out(player.id, ctx.current.week_start),
        ))
    return rows


def own_keys(db: Session) -> dict[int, list[str]]:
    """Which readers each player has their own key for ("Gemini", "Groq"). Never the keys."""
    out: dict[int, list[str]] = {}
    for player_id, provider in db.execute(select(PlayerKey.player_id, PlayerKey.provider).order_by(PlayerKey.provider)):
        out.setdefault(player_id, []).append({"gemini": "Gemini", "groq": "Groq"}.get(provider, provider))
    return out


def clean_name(ctx: Context, name: str, keep: Optional[Player] = None) -> str:
    name = " ".join(name.split())
    if not name:
        raise AdminError("Type a name.")
    if len(name) > NAME_MAX:
        raise AdminError(f"Keep the name to {NAME_MAX} characters.")
    this_week = monday_of(today())
    for player in ctx.players:
        span = ctx.spans.get(player.id)
        still_in = span is None or span.left_on is None or this_week < span.left_on
        if player is not keep and still_in and player.name.casefold() == name.casefold():
            raise AdminError(f"There is already a player called {player.name}.")
    return name


def add_player(db: Session, ctx: Context, name: str) -> tuple[Player, str]:
    """A new player who takes part from this week on. Returns them and their passcode."""
    name = clean_name(ctx, name)
    this_week = monday_of(today())
    in_battle = [p for p in ctx.players
                 if (span := ctx.spans.get(p.id)) is None or span.left_on is None or this_week < span.left_on]
    equity = ctx.players[0].start_equity if ctx.players else Decimal("100000")
    player = Player(name=name, accent_color=present.next_player_token([p.accent_color for p in in_battle]),
                    start_equity=equity)
    db.add(player)
    db.flush()
    started = monday_of(ctx.season.started_on)
    db.add(Participant(battle_id=ctx.battle.id, player_id=player.id,
                       joined_on=this_week if this_week > started else None))
    code = auth.generate_passcode()
    auth.set_passcode(db, player, code)
    db.commit()
    return player, code


def rename_player(db: Session, ctx: Context, player: Player, name: str) -> str:
    old = player.name
    player.name = clean_name(ctx, name, keep=player)
    db.commit()
    return old


def new_passcode(db: Session, player: Player) -> str:
    """A fresh passcode; the old one stops working and their devices are signed out."""
    code = auth.generate_passcode()
    auth.set_passcode(db, player, code)
    db.commit()
    return code


def remove_player(db: Session, ctx: Context, player: Player) -> int:
    """Take a player out of the battle. Their past weeks stay. Returns the first week they are out.

    A player who already confirmed this week keeps it: they are out from next week.
    """
    if player.is_admin:
        raise AdminError("The admin cannot be removed.")
    span = ctx.spans.get(player.id)
    if span is None:
        raise AdminError("That player is not in this battle.")
    if span.left_on is not None and span.left_on <= monday_of(today()):
        raise AdminError(f"{player.name} has already left.")
    span.left_on = _out_from(db, player)
    auth.sign_out_everywhere(db, player.id)
    db.execute(delete(PlayerKey).where(PlayerKey.player_id == player.id))  # their own keys leave with them
    db.commit()
    return week_number_of(ctx, span.left_on)


def _out_from(db: Session, player: Player) -> date:
    """The first week a player who stops now no longer takes part in: this one, or the next
    if they already confirmed this one (a confirmed week stays on the scoreboard)."""
    this_week = monday_of(today())
    confirmed = db.scalar(
        select(Submission.id).join(Week, Week.id == Submission.week_id)
        .where(Submission.player_id == player.id, Week.week_start == this_week, Submission.confirmed_at.is_not(None))
    )
    return this_week + timedelta(days=7) if confirmed else this_week


def make_view_only(db: Session, ctx: Context, player: Player) -> int:
    """Someone who signs in and sees every page but takes no part: out of the battle like a
    removed player, and never able to upload (auth.Viewer). Their devices stay signed in and
    their past weeks stay. Someone who already left can sign in again with their passcode.
    Returns the first week they are out of the battle.
    """
    if player.is_admin:
        raise AdminError("The admin runs the battle and cannot be view only.")
    if player.view_only:
        raise AdminError(f"{player.name} is already view only.")
    span = ctx.spans.get(player.id)
    if span is None:
        raise AdminError("That player is not in this battle.")
    if span.left_on is None:
        span.left_on = _out_from(db, player)
    player.view_only = True
    db.execute(delete(PlayerKey).where(PlayerKey.player_id == player.id))  # nothing left for them to read
    db.commit()
    return week_number_of(ctx, span.left_on)


def stop_viewing(db: Session, player: Player) -> None:
    """Someone view only can no longer sign in. Their past weeks stay."""
    if not player.view_only:
        raise AdminError(f"{player.name} is not view only.")
    player.view_only = False
    auth.sign_out_everywhere(db, player.id)
    db.commit()


@dataclass
class DeleteResult:
    name: str
    uploads: int
    files_left: int  # capture files that could not be deleted from storage


def picture_files(db: Session, player_id: Optional[int] = None) -> set[str]:
    """Where the remembered pictures and their thumbnails are kept."""
    rows = select(StoredPicture.stored_path, StoredPicture.thumb_path)
    if player_id is not None:
        rows = rows.where(StoredPicture.player_id == player_id)
    return {path for row in db.execute(rows) for path in row if path}


def delete_player(db: Session, ctx: Context, player: Player, confirm: str,
                  storage: Optional[Storage]) -> DeleteResult:
    """Delete a player and everything of theirs, as if they had never played: their uploads,
    readings, trades, feedback, keys and signed-in devices, the capture files, and the AI
    reviews and breakdowns of the weeks they were in (those name them; they can be written
    again). The other players' weeks are untouched. `confirm` must be the player's name.
    """
    if player.is_admin:
        raise AdminError("The admin cannot be deleted.")
    if " ".join(confirm.split()).casefold() != player.name.casefold():
        raise AdminError(f"Nothing was deleted: type {player.name} to confirm.")
    name, pid = player.name, player.id
    submissions = list(db.scalars(select(Submission.id).where(Submission.player_id == pid)))
    captures = list(db.scalars(select(Capture.id).where(Capture.submission_id.in_(submissions))))
    paths = set(db.scalars(select(Capture.stored_path).where(Capture.id.in_(captures))))
    paths |= set(db.scalars(select(Challenge.proof_path).where(Challenge.player_id == pid, Challenge.proof_path.is_not(None))))
    paths |= picture_files(db, pid)
    weeks = {w.id for w in ctx.every if ctx.plays(pid, w)}
    weeks |= set(db.scalars(select(Submission.week_id).where(Submission.player_id == pid)))
    db.execute(delete(Trade).where(Trade.player_id == pid))
    db.execute(delete(TradeChange).where(TradeChange.player_id == pid))
    db.execute(delete(UnfilledOrder).where(UnfilledOrder.player_id == pid))
    db.execute(delete(Extraction).where(Extraction.capture_id.in_(captures)))
    db.execute(delete(Capture).where(Capture.id.in_(captures)))
    db.execute(delete(StoredPicture).where(StoredPicture.player_id == pid, StoredPicture.parent_id.is_not(None)))
    db.execute(delete(StoredPicture).where(StoredPicture.player_id == pid))
    db.execute(delete(Submission).where(Submission.id.in_(submissions)))
    first = min((w.week_start for w in ctx.every if w.id in weeks), default=None)
    since = {w.id for w in ctx.every if first is not None and w.week_start >= first}  # season breakdowns name them too
    db.execute(delete(Review).where(Review.week_id.in_(weeks)))
    db.execute(delete(Insight).where(or_(Insight.week_id.in_(weeks),
                                         and_(Insight.scope == "season", Insight.week_id.in_(since)))))
    for model in (Feedback, SignIn, WidgetKey, PlayerKey, Participant, DayRecord, Challenge, MarketVote):
        db.execute(delete(model).where(model.player_id == pid))
    db.execute(delete(Player).where(Player.id == pid))
    control.forget_player(db, pid)
    db.commit()
    still_used = set(db.scalars(select(Capture.stored_path).where(Capture.stored_path.in_(paths))))
    files_left = 0
    for path in sorted(paths - still_used):  # a file another upload shares stays
        if storage is None:
            files_left += 1
            continue
        try:
            storage.delete(path)
        except (StorageError, OSError):
            files_left += 1
    return DeleteResult(name, len(submissions), files_left)


# ---------------------------------------------------------------------------
# Backup and reset
# ---------------------------------------------------------------------------

SKIPPED_TABLES = {"sign_ins", "player_keys", "widget_keys"}  # signed-in devices, players' own keys, widget keys
SKIPPED_COLUMNS = {("players", "passcode_hash")}  # passcodes are handed out again instead


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def backup(db: Session) -> bytes:
    """Every table as JSON: what a restore needs, nothing that signs anyone in."""
    tables = {}
    for table in Base.metadata.sorted_tables:
        if table.name in SKIPPED_TABLES:
            continue
        columns = [c for c in table.columns if (table.name, c.name) not in SKIPPED_COLUMNS]
        rows = db.execute(select(*columns).order_by(*table.primary_key.columns)).mappings()
        tables[table.name] = [{key: _plain(value) for key, value in row.items()} for row in rows]
    document = {
        "app": "TradeBattle",
        "made_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": "Capture images are not included; they stay in the bucket.",
        "tables": tables,
    }
    return json.dumps(document, indent=1, ensure_ascii=False).encode("utf-8")


@dataclass
class ResetResult:
    submissions: int
    weeks: int
    files_left: int  # capture files that could not be deleted from storage


def reset_season(db: Session, ctx: Context, storage: Optional[Storage]) -> ResetResult:
    """Clear every week of the season: uploads, readings, trades, reviews, breakdowns.

    Players, passcodes and the model-call counter stay. The season starts again
    this week, as week 1. Challenges are worked out from trades, so running ones go with
    them; a result a player put on their profile stays as it was written down.
    """
    paths = sorted(set(db.scalars(select(Capture.stored_path))) | picture_files(db))  # a re-upload can share a file
    submissions = db.scalar(select(func.count()).select_from(Submission)) or 0
    weeks = db.scalar(select(func.count()).select_from(Week).where(Week.season_id == ctx.season.id)) or 0
    for model in (Trade, TradeChange, UnfilledOrder, Extraction, Capture):
        db.execute(delete(model))
    db.execute(delete(StoredPicture).where(StoredPicture.parent_id.is_not(None)))
    for model in (StoredPicture, Submission, Review, Insight, DayRecord):
        db.execute(delete(model))
    for kept in db.scalars(select(Challenge).where(Challenge.on_profile, Challenge.result.is_not(None))):
        kept.result = {**kept.result, "frozen": True}
    db.flush()
    db.execute(delete(Challenge).where(Challenge.on_profile.is_(False)))
    for player in ctx.players:
        player.prop_notes = None
    for model in (Week, MarketVote, MarketWeek):
        db.execute(delete(model).where(model.season_id == ctx.season.id))
    options.write(db, "weeks", options.DEFAULTS["weeks"])  # they name weeks that are gone
    options.write(db, "app", {"needs": {}})
    this_week = monday_of(today())
    ctx.season.started_on = this_week
    for span in ctx.spans.values():  # a player who joined later now plays from the start
        if span.joined_on is not None and span.joined_on <= this_week:
            span.joined_on = None
    db.commit()
    files_left = 0
    for path in paths:
        if storage is None:
            files_left += 1
            continue
        try:
            storage.delete(path)
        except (StorageError, OSError):
            files_left += 1
    return ResetResult(submissions, weeks, files_left)
