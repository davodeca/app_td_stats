"""Changing orders that are already saved, while their week is open.

The rules are the check page's: a value must parse, an order must fall inside its week, and what
is typed by hand is marked so. Every change leaves a line in the log with the values from before
(app/changes.py) and can be undone. After a change the week is checked again from its orders, so
the reconciliation, the breakdown, the challenges and the profile all follow the same rows.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import changes, checks, extraction, instruments, scoring, services
from .models import DayRecord, Player, Submission, Trade, TradeChange, Week, utcnow

FIELDS = changes.VALUES
LABELS = services.FIELD_LABELS | {"equity": "Equity", "order_type": "Order type", "commission": "Commission"}
MAIN = ("symbol", "side", "qty", "fill_price", "pnl", "commission", "closing_time")
MORE = ("order_type", "order_id", "stop_price", "stop_loss", "take_profit", "placing_time")


class EditError(ValueError):
    """The change was not made; `errors` says why, per field."""

    def __init__(self, errors: dict[str, str]):
        super().__init__(" ".join(errors.values()))
        self.errors = errors


# Named by a word in the address, so a link can never put its own sentence on the page.
EQUITY_PROBLEMS = {
    "number": "Enter your equity as a number greater than 0.",
    "none": "This day was saved without an equity.",
}


def shown(trade: Optional[Trade], day: Optional[date] = None) -> dict[str, str]:
    """The form's values for an order, or for a new one."""
    if trade is None:
        return {name: (f"{day} " if name == "closing_time" and day else "") for name in FIELDS}
    return {name: services.format_value(getattr(trade, name)) for name in FIELDS}


def read(form: Mapping[str, str], week: Week) -> dict[str, Any]:
    """The typed values, checked. Raises EditError."""
    errors: dict[str, str] = {}
    values: dict[str, Any] = {}
    for name in FIELDS:
        typed = (form.get(name) or "").strip()
        try:
            value = extraction.parse_typed_number(typed) if name in extraction.NUMERIC_FIELDS else extraction.normalise(name, typed)
        except extraction.Unparseable:
            errors[name] = ("Enter a number like 1234.50." if name in extraction.NUMERIC_FIELDS
                            else "Enter a date and time like 2026-01-31 14:05:00.")
            continue
        limit = services.TEXT_LIMITS.get(name)
        if limit and isinstance(value, str) and len(value) > limit:
            errors[name] = f"Keep this under {limit} characters."
            continue
        if name in changes.TIMES and isinstance(value, str):
            value = datetime.fromisoformat(value)
        if value is None and name in extraction.REQUIRED_FIELDS:
            errors[name] = "Required."
        values[name] = value
    if not errors:
        errors = checks.sanity_violations(
            side=values["side"], qty=values["qty"], prices={"fill_price": values["fill_price"]},
            closing_time=values["closing_time"], week_start=week.week_start, week_end=week.week_end)
    if errors:
        raise EditError(errors)
    return values


def _same(a: Any, b: Any) -> bool:
    return (a in (None, "") and b in (None, "")) or a == b


def _submission(db: Session, player_id: int, week_id: int) -> Submission:
    submission = db.scalar(select(Submission).where(Submission.player_id == player_id, Submission.week_id == week_id))
    if submission is None or submission.confirmed_at is None:
        raise EditError({"_form": "Nothing is saved in this week yet. Send the day's pictures first."})
    return submission


def _twin(db: Session, player_id: int, order_id: Optional[str], but: Optional[int] = None) -> bool:
    if not order_id:
        return False
    rows = select(Trade.id).where(Trade.player_id == player_id, Trade.order_id == order_id)
    return db.scalar(rows.where(Trade.id != but) if but else rows) is not None


def change(db: Session, trade: Trade, form: Mapping[str, str], by: Player) -> Optional[TradeChange]:
    """Edit a saved order. None when nothing is different."""
    week = db.get(Week, trade.week_id)
    values = read(form, week)
    different = [name for name in FIELDS if not _same(getattr(trade, name), values[name])]
    if not different:
        return None
    if "order_id" in different and _twin(db, trade.player_id, values["order_id"], trade.id):
        raise EditError({"order_id": "Another saved order has this ID already."})
    before = changes.values_of(trade)
    sources = dict(trade.field_sources or {})
    for name in different:
        setattr(trade, name, values[name])
        sources[name] = "human"
    trade.field_sources, trade.human_edited = sources, True
    trade.flags = [f for f in trade.flags or [] if not (f == scoring.TIME_UNKNOWN and "closing_time" in different)]
    line = changes.note(db, player_id=trade.player_id, week_id=trade.week_id, trade_id=trade.id, kind="edited", by=by,
                        label=changes.label_of(before), before=before, after=changes.values_of(trade))
    recheck(db, trade.player_id, week)
    db.commit()
    return line


def add(db: Session, player: Player, week: Week, form: Mapping[str, str], by: Player) -> Trade:
    """An order no picture shows, typed in by hand after the week was saved."""
    submission = _submission(db, player.id, week.id)
    values = read(form, week)
    if _twin(db, player.id, values["order_id"]):
        raise EditError({"order_id": "This order is saved already."})
    trade = Trade(player_id=player.id, week_id=week.id, **values, confidence=None, needs_review=False, human_edited=True,
                  field_sources={name: "human" for name in FIELDS}, flags=[])
    submission.trades.append(trade)
    db.flush()
    changes.note(db, player_id=player.id, week_id=week.id, trade_id=trade.id, kind="added", by=by,
                 label=changes.label_of(changes.values_of(trade)), after=changes.values_of(trade))
    recheck(db, player.id, week)
    db.commit()
    return trade


def remove(db: Session, trade: Trade, by: Player) -> TradeChange:
    before, week = changes.values_of(trade), db.get(Week, trade.week_id)
    line = changes.note(db, player_id=trade.player_id, week_id=trade.week_id, trade_id=trade.id, kind="removed", by=by,
                        label=changes.label_of(before), before=before)
    trade.submission.trades.remove(trade)
    db.flush()
    recheck(db, line.player_id, week)
    db.commit()
    return line


def undo(db: Session, line: TradeChange, by: Player) -> None:
    """Put back what a change replaced. The log keeps both lines."""
    if line.undone_at is not None or line.kind not in ("edited", "added", "removed"):
        raise EditError({"_form": "This change cannot be undone."})
    later = db.scalar(select(TradeChange.id).where(
        TradeChange.trade_id == line.trade_id, TradeChange.id > line.id, TradeChange.undone_at.is_(None)))
    if later is not None:
        raise EditError({"_form": "This order was changed again after that. Undo the newest change first."})
    trade = db.get(Trade, line.trade_id)
    week = db.get(Week, line.week_id)
    if line.kind == "removed":
        submission = _submission(db, line.player_id, line.week_id)
        values = changes.restored(line.before)
        if _twin(db, line.player_id, values["order_id"]):
            raise EditError({"_form": "This order is saved again already."})
        back = Trade(player_id=line.player_id, week_id=line.week_id, **values, needs_review=False)
        submission.trades.append(back)
        db.flush()
        for other in db.scalars(select(TradeChange).where(TradeChange.trade_id == line.trade_id)):
            other.trade_id = back.id  # its history stays with it
    elif trade is None:
        raise EditError({"_form": "This order is no longer here."})
    elif line.kind == "added":
        trade.submission.trades.remove(trade)
    else:
        for name, value in changes.restored(line.before).items():
            setattr(trade, name, value)
    line.undone_at = utcnow()
    db.flush()
    recheck(db, line.player_id, week)
    db.commit()


def set_equity(db: Session, player: Player, week: Week, record: DayRecord, typed: str, by: Player) -> bool:
    """Correct the equity saved with a day. The week's return is measured to its last day with one."""
    try:
        equity = extraction.parse_typed_number(typed)
    except extraction.Unparseable:
        equity = None
    if equity is None or equity <= 0:
        raise EditError({"equity": EQUITY_PROBLEMS["number"]})
    if record.confirmed_at is None or record.equity is None and not by.is_admin:
        raise EditError({"equity": EQUITY_PROBLEMS["none"]})
    if record.equity is not None and Decimal(record.equity) == equity:
        return False
    submission = _submission(db, player.id, week.id)
    changes.note(db, player_id=player.id, week_id=week.id, kind="equity", by=by, label=f"Equity of {record.day:%A} {record.day.day} {record.day:%b}",
                 before={"equity": changes.plain(Decimal(record.equity)) if record.equity is not None else None}, after={"equity": changes.plain(equity)})
    record.equity = equity
    last = _last_equity_day(db, submission)
    if last is not None and last.id == record.id:
        submission.end_equity = equity
    db.flush()
    recheck(db, player.id, week)
    db.commit()
    return True


def _last_equity_day(db: Session, submission: Submission) -> Optional[DayRecord]:
    return db.scalar(select(DayRecord).where(
        DayRecord.player_id == submission.player_id, DayRecord.week_id == submission.week_id,
        DayRecord.equity.is_not(None), DayRecord.confirmed_at.is_not(None)).order_by(DayRecord.batch.desc()).limit(1))


def recheck(db: Session, player_id: int, week: Week) -> None:
    """Pair, check and reconcile a changed week again, and the later weeks its orders reach into."""
    db.flush()
    trades = list(db.scalars(select(Trade).join(Week, Week.id == Trade.week_id).where(
        Trade.player_id == player_id, Week.season_id == week.season_id).order_by(Trade.closing_time, Trade.id)))
    closures = scoring.pair_fifo(trades)
    touched = {week.id} | {t.week_id for t in trades if t.closing_time.date() > week.week_end}
    for position, trade in enumerate(trades):
        if trade.week_id not in touched:
            continue
        closure = closures.get(position)
        trade.entry_price = closure.entry_price if closure else None
        trade.exit_price = trade.fill_price if closure else None
        off = False
        if closure is not None and trade.pnl is not None:
            off = not checks.check_trade_pnl(closure.entry_price, trade.fill_price, closure.closed_qty, closure.direction,
                                             trade.commission, trade.pnl, instruments.point_value(trade.symbol)).ok
        trade.flags = [f for f in trade.flags or [] if f != "pnl_mismatch"] + (["pnl_mismatch"] if off else [])
        trade.needs_review = off
    player = db.get(Player, player_id)
    for submission in db.scalars(select(Submission).join(Week, Week.id == Submission.week_id).where(
        Submission.player_id == player_id, Submission.week_id.in_(touched), Submission.confirmed_at.is_not(None),
    ).order_by(Week.week_start)):
        this = db.get(Week, submission.week_id)
        upto = [t for t in trades if t.closing_time.date() <= this.week_end]
        still_open = scoring.open_positions(upto)
        noted = dict(submission.checks or {})
        noted["open_positions"] = {symbol: str(qty) for symbol, qty in still_open.items()}
        last = _last_equity_day(db, submission)
        # A day saved after the last equity adds trades that equity cannot know about: the old check stands.
        current = last is None or last.batch == submission.confirmed_batch
        if submission.end_equity is not None and current:
            stats = scoring.week_stats(upto, this.week_start, this.week_end)
            start = services.start_of_week_equity(db, player, this)
            rec = checks.reconcile(stats.closed_pnl, start, Decimal(submission.end_equity), stats.opening_commission)
            submission.reconciled, submission.reconcile_gap = rec.ok or bool(still_open), rec.gap
            noted["reconciliation"], noted["start_of_week_equity"] = rec.as_dict(), str(start)
        submission.checks = noted
