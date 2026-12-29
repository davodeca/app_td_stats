"""The log of what happened to saved orders after they were saved (table trade_changes).

Only writes and reads the log. Changing an order is in app/edits.py; a week started over is in
services.store_submission. Both leave a line here, with every value from before.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import present
from .models import Player, Submission, Trade, TradeChange

# What makes an order what it is. The rest of the row is worked out from these, or says where they came from.
VALUES = ("symbol", "side", "order_type", "qty", "fill_price", "commission", "pnl", "closing_time", "order_id",
          "stop_price", "take_profit", "stop_loss", "placing_time")
KEPT = VALUES + ("capture_id", "confidence", "human_edited", "field_sources", "flags")
NUMBERS = {"qty", "fill_price", "commission", "pnl", "stop_price", "take_profit", "stop_loss"}
TIMES = {"closing_time", "placing_time"}
KINDS = {"edited": "Edited", "added": "Added by hand", "removed": "Removed", "restarted": "Week started over",
         "equity": "Equity changed"}


def plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    return value.isoformat() if isinstance(value, datetime) else value


def values_of(trade: Trade) -> dict:
    return {name: plain(getattr(trade, name)) for name in KEPT}


def restored(values: dict) -> dict:
    """The stored values as the columns hold them."""
    out: dict[str, Any] = {}
    for name in KEPT:
        value = values.get(name)
        if value is not None and name in NUMBERS:
            value = Decimal(value)
        elif value is not None and name in TIMES:
            value = datetime.fromisoformat(value)
        out[name] = value
    return out


def label_of(values: dict) -> str:
    """'Buy 2 MNQH2027 at 21,350.25'"""
    side = present.word(values.get("side"))
    return f"{side} {values.get('qty') or '?'} {values.get('symbol') or '?'} at {values.get('fill_price') or '?'}"[:120]


def note(db: Session, *, player_id: int, week_id: int, kind: str, label: str, by: Optional[Player], trade_id: Optional[int] = None,
         before: Optional[dict] = None, after: Optional[dict] = None) -> TradeChange:
    line = TradeChange(player_id=player_id, week_id=week_id, trade_id=trade_id, kind=kind, label=label[:120],
                       before=before, after=after, by_id=by.id if by is not None else player_id)
    db.add(line)
    return line


def note_restart(db: Session, submission: Submission, by: Optional[Player]) -> None:
    """Before a week starts over: every saved order it drops, and the equity."""
    if submission.confirmed_at is None:
        return
    orders = [values_of(t) | {"id": t.id} for t in submission.trades]
    note(db, player_id=submission.player_id, week_id=submission.week_id, kind="restarted", by=by,
         label=f"{present.plural(len(orders), 'saved order')} dropped",
         before={"orders": orders, "equity": plain(submission.end_equity), "notes": submission.notes})


def differences(line: TradeChange) -> list[tuple[str, str, str]]:
    """(field, before, after) for what an edit changed."""
    before, after = line.before or {}, line.after or {}
    return [(name, before.get(name) or "", after.get(name) or "") for name in VALUES + ("equity",)
            if (before.get(name) or "") != (after.get(name) or "") and (line.kind in ("edited", "equity"))]


def of_week(db: Session, player_id: int, week_id: int) -> list[TradeChange]:
    return list(db.scalars(select(TradeChange).where(
        TradeChange.player_id == player_id, TradeChange.week_id == week_id).order_by(TradeChange.id.desc())))


def of_trade(db: Session, trade_id: int) -> list[TradeChange]:
    return list(db.scalars(select(TradeChange).where(TradeChange.trade_id == trade_id).order_by(TradeChange.id.desc())))
