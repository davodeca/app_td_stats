"""Arithmetic cross-checks and duplicate detection. Python only, never the model.

These exist to catch a misread digit that looks perfectly plausible in a table.
    1. per closed trade: (exit - entry) * qty * direction * point value - commission vs the P&L column, within 1%
    2. reconciliation: sum of closed-trade P&L vs the week's equity change, within 2%
    3. sanity bounds on every row
    4. one order captured twice (overlapping scroll captures) is one trade
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Optional

from .instruments import same_instrument
from .scoring import TIME_UNKNOWN
from .extraction import NEEDS_REVIEW, OPTIONAL_COLUMNS, FieldResult, RowResult

PNL_TOLERANCE_PCT = Decimal(1)
RECONCILE_TOLERANCE_PCT = Decimal(2)
DUPLICATE_WINDOW_SECONDS = 60
MIN_TOLERANCE = Decimal("0.01")  # one cent: below this a "gap" is display rounding
VALID_SIDES = ("buy", "sell")
ZERO = Decimal(0)


def tolerance_for(a: Decimal, b: Decimal, pct: Decimal) -> Decimal:
    return max(max(abs(a), abs(b)) * pct / Decimal(100), MIN_TOLERANCE)


# -- check 1 ----------------------------------------------------------------

@dataclass(frozen=True)
class PnlCheck:
    expected: Decimal  # from the arithmetic
    shown: Decimal  # from the P&L column
    ok: bool

    @property
    def difference(self) -> Decimal:
        return self.shown - self.expected


def expected_pnl(
    entry: Decimal, exit_: Decimal, qty: Decimal, direction: int, commission: Decimal, point_value: Decimal = Decimal(1),
) -> Decimal:
    return (exit_ - entry) * qty * direction * point_value - commission


def check_trade_pnl(
    entry: Decimal, exit_: Decimal, qty: Decimal, direction: int,
    commission: Optional[Decimal], pnl_shown: Decimal, point_value: Decimal = Decimal(1),
) -> PnlCheck:
    """Check 1. A mismatch means one of the five numbers was misread."""
    expected = expected_pnl(entry, exit_, qty, direction, commission or ZERO, point_value)
    ok = abs(expected - pnl_shown) <= tolerance_for(expected, pnl_shown, PNL_TOLERANCE_PCT)
    return PnlCheck(expected, pnl_shown, ok)


# -- check 2 ----------------------------------------------------------------

@dataclass(frozen=True)
class Reconciliation:
    closed_pnl: Decimal
    opening_commission: Decimal
    expected_change: Decimal  # closed_pnl - opening_commission
    equity_change: Decimal  # end_equity - start_of_week_equity
    gap: Decimal  # equity_change - expected_change: the unexplained amount
    tolerance: Decimal
    ok: bool

    def as_dict(self) -> dict:
        return {
            "closed_pnl": str(self.closed_pnl),
            "opening_commission": str(self.opening_commission),
            "expected_change": str(self.expected_change),
            "equity_change": str(self.equity_change),
            "gap": str(self.gap),
            "tolerance": str(self.tolerance),
            "ok": self.ok,
        }


def reconcile(
    closed_pnl: Decimal,
    start_of_week_equity: Decimal,
    end_equity: Decimal,
    opening_commission: Decimal = ZERO,
) -> Reconciliation:
    """Check 2. The week's closed-trade P&L must explain the equity change within 2%.

    Commission paid on fills that only opened a position also moves equity, and
    it is a number we have read, so it is subtracted rather than left to show up
    as a false gap. With zero commission this is exactly the spec's formula.
    """
    expected = closed_pnl - opening_commission
    change = end_equity - start_of_week_equity
    gap = change - expected
    tolerance = tolerance_for(expected, change, RECONCILE_TOLERANCE_PCT)
    return Reconciliation(closed_pnl, opening_commission, expected, change, gap, tolerance, abs(gap) <= tolerance)


# -- check 3 ----------------------------------------------------------------

def sanity_violations(
    *, side: Any, qty: Optional[Decimal], prices: dict[str, Optional[Decimal]],
    closing_time: Optional[datetime], week_start: date, week_end: date,
) -> dict[str, str]:
    """Check 3. Returns {field: what is wrong}; empty when the row is sane."""
    problems: dict[str, str] = {}
    if side not in VALID_SIDES:
        problems["side"] = "Side must be buy or sell."
    if qty is None or qty <= 0:
        problems["qty"] = "Quantity must be greater than 0."
    for name, price in prices.items():
        if price is not None and price <= 0:
            problems[name] = "Price must be greater than 0."
    if prices.get("fill_price") is None:
        problems.setdefault("fill_price", "Fill price is required.")
    if closing_time is None:
        problems["closing_time"] = "Closing time is required."
    elif not (week_start <= closing_time.date() <= week_end):
        problems["closing_time"] = (
            f"Closing time is outside the submitted week ({week_start} to {week_end})."
        )
    return problems


# -- check 4 ----------------------------------------------------------------

def _parse_iso(value: Any) -> Optional[datetime]:
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def _digit_lost(a: Any, b: Any) -> bool:
    """Is one of these order IDs the other with a single digit left out? In a run of equal digits
    ("3973322525") both readers can drop the same one, so the two readings agree and are wrong."""
    short, long_ = sorted((str(a), str(b)), key=len)
    if len(long_) - len(short) != 1 or len(short) < 5:
        return False
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def same_order(a: RowResult, b: RowResult) -> bool:
    """Check 4. Same order_id, or the same fill within 60 seconds, is ONE trade.

    Only values both passes agreed on are used as evidence. Two rows that each
    carry an agreed order id are compared on the id alone: different ids are two
    orders even when everything else is identical.
    """
    id_a, id_b = a.accepted("order_id"), b.accepted("order_id")
    if id_a is not None and id_b is not None and not _digit_lost(id_a, id_b):
        return id_a == id_b
    if not same_instrument(a.accepted("symbol") or "", b.accepted("symbol") or ""):
        return False  # with or without its exchange: a phone and a computer print the symbol differently
    for name in ("side", "qty", "fill_price"):
        value_a, value_b = a.accepted(name), b.accepted(name)
        if value_a is None or value_b is None or value_a != value_b:
            return False
    time_a, time_b = _parse_iso(a.accepted("closing_time")), _parse_iso(b.accepted("closing_time"))
    if time_a is None or time_b is None:
        return False
    return abs((time_a - time_b).total_seconds()) <= DUPLICATE_WINDOW_SECONDS


def matches_saved(row: RowResult, saved: Any) -> bool:
    """A freshly read row that is an order already confirmed on an earlier day.

    A later day's History tab still lists the earlier days' orders. The saved
    order holds confirmed values, so the row's readings count even where the two
    passes disagreed, as long as there is a reading. `saved` is a Trade or an
    UnfilledOrder (anything with order_id, symbol, side, qty and closing_time).
    """
    row_id, saved_id = row.value("order_id"), getattr(saved, "order_id", None)
    if row_id is not None and saved_id and not _digit_lost(row_id, saved_id):
        return str(row_id) == str(saved_id)
    if not same_instrument(row.value("symbol") or "", getattr(saved, "symbol", "") or ""):
        return False
    names = ("side", "qty", "fill_price") if hasattr(saved, "fill_price") else ("side", "qty")
    for name in names:
        value, kept = row.value(name), getattr(saved, name, None)
        if value is None or kept is None or value != kept:
            return False
    closing, kept_time = _parse_iso(row.value("closing_time")), getattr(saved, "closing_time", None)
    if closing is None or kept_time is None:
        return False
    if TIME_UNKNOWN in (getattr(saved, "flags", None) or ()):
        # Saved from the Balance history, at the time of its close: this is the order with its own time.
        return closing <= kept_time + timedelta(seconds=DUPLICATE_WINDOW_SECONDS)
    return abs((closing - kept_time).total_seconds()) <= DUPLICATE_WINDOW_SECONDS


def _merge_field(name: str, a: FieldResult, b: FieldResult) -> FieldResult:
    """Combine two readings of the same cell from overlapping captures.

    A clean reading in one capture can settle a cell that was cut off in the
    other, but two different readings are never resolved automatically.
    """
    confidence = min(a.confidence, b.confidence)
    candidates = list(a.candidates)
    candidates += [c for c in b.candidates if c not in candidates]
    if not a.flagged and not b.flagged:
        if name == "symbol" and same_instrument(a.value or "", b.value or ""):
            return FieldResult(max(a.value, b.value, key=len), a.status, None, candidates, confidence)
        if name == "closing_time" and a.value and b.value and a.value.endswith(":00") and not b.value.endswith(":00"):
            return FieldResult(b.value, b.status, None, candidates, confidence)  # the one printed with its seconds
        if a.value == b.value or name == "closing_time":
            # Times within the duplicate window are the same fill; keep the first.
            return FieldResult(a.value, a.status, None, candidates, confidence)
        if name == "order_id" and a.value and b.value and _digit_lost(a.value, b.value):
            return FieldResult(max(a.value, b.value, key=len), a.status, None, candidates, confidence)
        if name in OPTIONAL_COLUMNS and (a.value is None or b.value is None):
            # One capture shows the column (say, Stop Loss) and the other does not.
            kept = a if a.value is not None else b
            return FieldResult(kept.value, kept.status, None, candidates, kept.confidence)
        return FieldResult(None, NEEDS_REVIEW, "duplicate_conflict", candidates, confidence)
    if a.flagged and b.flagged:
        value = a.value if a.value == b.value else None
        return FieldResult(value, NEEDS_REVIEW, a.reason, candidates, confidence)
    clean, unsure = (a, b) if not a.flagged else (b, a)
    if all(candidate == clean.value for candidate in unsure.candidates):
        return FieldResult(clean.value, clean.status, None, candidates, clean.confidence)
    return FieldResult(None, NEEDS_REVIEW, "duplicate_conflict", candidates, confidence)


def dedupe_rows(rows: list[RowResult]) -> tuple[list[RowResult], int]:
    """Collapse rows that are the same order seen in more than one capture.

    Returns the unique rows (first-seen order) and how many rows were merged away.
    """
    unique: list[RowResult] = []
    merged = 0
    for row in rows:
        for index, kept in enumerate(unique):
            if same_order(kept, row):
                fields = {n: _merge_field(n, kept.fields[n], row.fields[n]) for n in kept.fields}
                ids = kept.capture_ids + [c for c in row.capture_ids if c not in kept.capture_ids]
                unique[index] = RowResult(fields, ids, kept.marks + [m for m in row.marks if m not in kept.marks])
                merged += 1
                break
        else:
            unique.append(row)
    return unique, merged
