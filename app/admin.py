"""What the admin can do: add, rename and remove players, hand out passcodes,
download a backup and clear the season's weeks.

No web imports: main.py's /admin routes call these.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from . import auth, present
from .db import Base
from .models import (
    Capture, Extraction, Insight, Participant, Player, PlayerKey, Review, SignIn, Submission, Trade, UnfilledOrder,
    Week,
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
    devices: int  # signed-in devices
    last_seen: Optional[datetime]
    joined_week: Optional[int]  # week number they joined in; None: from the start
    left_week: Optional[int]  # week number of the first week they were out


def week_number_of(ctx: Context, day: Optional[date]) -> Optional[int]:
    if day is None:
        return None
    return (day - monday_of(ctx.season.started_on)).days // 7 + 1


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
            player=player, span=span, playing=left is None or this_week < left,
            devices=devices.get(player.id, 0), last_seen=seen.get(player.id),
            joined_week=week_number_of(ctx, joined) if joined and joined > monday_of(ctx.season.started_on) else None,
            left_week=week_number_of(ctx, left),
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
    this_week = monday_of(today())
    if span.left_on is not None and span.left_on <= this_week:
        raise AdminError(f"{player.name} has already left.")
    confirmed = db.scalar(
        select(Submission.id).join(Week, Week.id == Submission.week_id)
        .where(Submission.player_id == player.id, Week.week_start == this_week, Submission.confirmed_at.is_not(None))
    )
    span.left_on = this_week + timedelta(days=7) if confirmed else this_week
    auth.sign_out_everywhere(db, player.id)
    db.execute(delete(PlayerKey).where(PlayerKey.player_id == player.id))  # their own keys leave with them
    db.commit()
    return week_number_of(ctx, span.left_on)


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
    this week, as week 1.
    """
    paths = sorted(set(db.scalars(select(Capture.stored_path))))  # a re-upload can share a file
    submissions = db.scalar(select(func.count()).select_from(Submission)) or 0
    weeks = db.scalar(select(func.count()).select_from(Week).where(Week.season_id == ctx.season.id)) or 0
    for model in (Trade, UnfilledOrder, Extraction, Capture, Submission, Review, Insight):
        db.execute(delete(model))
    db.execute(delete(Week).where(Week.season_id == ctx.season.id))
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
