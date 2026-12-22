"""The Trade history tab: closed trades, put together from pictures that each show a part of them.

The tab lists one block per closed trade: its symbol and side, an Exit line and an Entry line (time,
order ID, price), then its size, net P&L and commission. On a phone the table is wider and longer
than the screen, so one picture has the times and prices, the next one the sizes and P&L, and the
blocks at the edges are cut. Order IDs join the pieces of one trade; a size joins its trade when the
arithmetic proves it: (exit - entry) x size x point value, less commission, is the net P&L printed.

Pure Python: no database, no model.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import product
from typing import Any, Iterable, Optional, Sequence

from . import instruments
from .extraction import AGREED, NEEDS_REVIEW, TRADE_FIELDS, FieldResult

ZERO = Decimal(0)
SAME_MINUTE = 60  # seconds: the tab prints times without their seconds, the other tabs with them
ZONE_STEP, ZONE_MOST = 15 * 60, 14 * 3600  # a phone and a computer may show the same order in two time zones
LEGS = ("entry", "exit")


def times_clash(a: datetime, b: datetime) -> bool:
    """Can one order not have both of these times? Seconds may be cut off, and two devices may be set
    to two time zones (a whole number of quarter hours, never as much as a day)."""
    apart = abs((a - b).total_seconds())
    if apart <= SAME_MINUTE:
        return False
    beside = apart % ZONE_STEP
    return apart > ZONE_MOST + SAME_MINUTE or min(beside, ZONE_STEP - beside) > SAME_MINUTE


def clashing_orders(dated: Iterable[tuple[str, datetime]]) -> dict[str, tuple[datetime, datetime]]:
    """Order IDs printed with two times that cannot both be true, each with two of them."""
    first: dict[str, datetime] = {}
    clashes: dict[str, tuple[datetime, datetime]] = {}
    for order_id, when in dated:
        seen = first.setdefault(order_id, when)
        if order_id not in clashes and times_clash(seen, when):
            clashes[order_id] = (min(seen, when), max(seen, when))
    return clashes


@dataclass
class ClosedTrade:
    cells: dict[str, FieldResult]
    numbers: list[int] = field(default_factory=list)  # the pictures it was read from, as the page counts them
    capture_ids: list[int] = field(default_factory=list)

    def value(self, name: str) -> Any:
        cell = self.cells[name]
        return None if cell.flagged else cell.value

    def readings(self, name: str) -> list[Any]:
        """What the cell may say: its agreed value, or each reading of a doubtful one."""
        cell = self.cells[name]
        if not cell.flagged:
            return [] if cell.value is None else [cell.value]
        return list(cell.candidates)

    def time(self, name: str) -> Optional[datetime]:
        value = self.value(name)
        return datetime.fromisoformat(value) if value else None

    @property
    def direction(self) -> int:
        return {"long": 1, "buy": 1, "short": -1, "sell": -1}.get(self.value("side") or "", 0)

    @property
    def priced(self) -> bool:
        return bool(self.readings("entry_price") and self.readings("exit_price"))

    @property
    def sized(self) -> bool:
        return bool(self.readings("qty"))

    @property
    def whole(self) -> bool:
        """Both lines are in the picture, so its symbol and side stand beside them."""
        return bool(self.value("entry_order_id") and self.value("exit_order_id"))

    def settle(self, name: str, value: Any) -> None:
        self.cells[name] = FieldResult(value, AGREED, None, [value], self.cells[name].confidence)


def pieces_of(number: int, capture_id: int, records: Sequence[dict[str, FieldResult]]) -> list[ClosedTrade]:
    """The blocks of one picture. A block with no price, order ID or size on it says nothing."""
    out = []
    for record in records:
        piece = ClosedTrade({name: record.get(name) or FieldResult() for name in TRADE_FIELDS}, [number], [capture_id])
        if any(piece.readings(n) for n in ("qty", "entry_price", "exit_price", "entry_order_id", "exit_order_id")):
            out.append(piece)
    return out


def leg_times(pieces: Sequence[ClosedTrade]) -> list[tuple[str, datetime]]:
    out = []
    for piece in pieces:
        for leg in LEGS:
            order_id, when = piece.value(f"{leg}_order_id"), piece.time(f"{leg}_time")
            if order_id and when:
                out.append((order_id, when))
    return out


def _same_trade(a: ClosedTrade, b: ClosedTrade) -> bool:
    """One line's order ID in common, and the other line's not different: one order can open two
    trades that close apart, and close one trade while it opens the next."""
    common = False
    for leg in LEGS:
        one, two = a.value(f"{leg}_order_id"), b.value(f"{leg}_order_id")
        if one and two:
            if one != two:
                return False
            common = True
    return common


def _join_cell(name: str, a: FieldResult, b: FieldResult) -> FieldResult:
    a_says, b_says = a.value is not None or a.candidates, b.value is not None or b.candidates
    if not a_says or not b_says:
        return a if a_says else b
    seen = list(a.candidates or [a.value])
    seen += [c for c in (b.candidates or [b.value]) if c not in seen]
    if not a.flagged and not b.flagged:
        if a.value == b.value:
            return a
        if name.endswith("_time"):  # the same order: one picture prints the seconds, or another time zone
            return b if a.value.endswith(":00") and not b.value.endswith(":00") else a
        if name == "symbol" and instruments.same_instrument(a.value, b.value):
            return a if len(a.value) >= len(b.value) else b
    elif not a.flagged and a.value in b.candidates:
        return a
    elif not b.flagged and b.value in a.candidates:
        return b
    return FieldResult(None, NEEDS_REVIEW, "duplicate_conflict", seen, min(a.confidence, b.confidence))


def _join(a: ClosedTrade, b: ClosedTrade) -> ClosedTrade:
    cells = {name: _join_cell(name, a.cells[name], b.cells[name]) for name in TRADE_FIELDS}
    if a.whole != b.whole:
        # A block cut by the edge has lost the line its symbol stands on, and a reader may have given
        # it the symbol of the block next to it. The whole block knows better.
        better = a if a.whole else b
        for name in ("symbol", "side"):
            if better.value(name):
                cells[name] = better.cells[name]
    return ClosedTrade(cells, a.numbers + [n for n in b.numbers if n not in a.numbers],
                       a.capture_ids + [c for c in b.capture_ids if c not in a.capture_ids])


NET_TOLERANCE = Decimal("0.0005")


def _adds_up(entry: Decimal, exit_: Decimal, qty: Decimal, direction: int, point: Decimal,
             commission: Decimal, net: Decimal) -> bool:
    gross = (exit_ - entry) * qty * direction * point
    room = max(Decimal("0.02"), abs(net) * NET_TOLERANCE)
    return abs(gross - commission - net) <= room


def _proofs(prices: ClosedTrade, sizes: ClosedTrade) -> list[dict[str, Any]]:
    """Every way to read the cells of the two so that size, prices and net P&L fit each other."""
    direction = prices.direction or sizes.direction
    symbol = prices.value("symbol") or sizes.value("symbol")
    if not direction or not symbol:
        return []
    point = instruments.point_value(symbol)
    fees = sizes.readings("commission") or prices.readings("commission") or [ZERO]
    out = []
    for entry, exit_, qty, net, fee in product(
        prices.readings("entry_price"), prices.readings("exit_price"), sizes.readings("qty"), sizes.readings("net_pnl"), fees,
    ):
        if qty > 0 and _adds_up(entry, exit_, qty, direction, point, abs(fee), net):
            out.append({"entry_price": entry, "exit_price": exit_, "qty": qty, "net_pnl": net})
    return out


def _prove(trade: ClosedTrade) -> bool:
    """Settle doubtful figures when exactly one reading of them fits the others."""
    proofs = _proofs(trade, trade)
    if len(proofs) != 1:
        return False
    for name, value in proofs[0].items():
        if trade.cells[name].flagged:
            trade.settle(name, value)
    return True


def combine(pieces: Sequence[ClosedTrade]) -> tuple[list[ClosedTrade], list[ClosedTrade]]:
    """One ClosedTrade per trade, and the sizes that no picture shows the prices of."""
    trades: list[ClosedTrade] = []
    sizes: list[ClosedTrade] = []
    for piece in pieces:
        if not (piece.value("entry_order_id") or piece.value("exit_order_id") or piece.priced):
            sizes.append(piece)
            continue
        joined = piece
        for other in [t for t in trades if _same_trade(t, piece)]:
            if _same_trade(other, joined):
                trades.remove(other)
                joined = _join(other, joined)
        trades.append(joined)

    left: list[ClosedTrade] = []
    for size in sizes:
        fitting = [t for t in trades if t.priced and _fits_symbol(t, size) and _proofs(t, size)]
        open_ones = [t for t in fitting if not t.sized]
        if open_ones:
            target = open_ones[0]
            trades[trades.index(target)] = _join(target, size)
        elif not fitting:  # a trade that has its size already is this one seen twice
            left.append(size)
    # A currency pair's P&L is converted into dollars, so its figures prove nothing here. One trade of
    # the symbol without a size and one size without a trade still belong together.
    for size in list(left):
        same = [t for t in trades if t.priced and not t.sized and size.value("symbol") and _fits_symbol(t, size)]
        rivals = [s for s in left if s.value("symbol") and same and _fits_symbol(same[0], s)]
        if len(same) == 1 and len(rivals) == 1 and size.readings("net_pnl"):
            trades[trades.index(same[0])] = _join(same[0], size)
            left.remove(size)
    for trade in trades:
        if any(trade.cells[name].flagged for name in ("entry_price", "exit_price", "qty", "net_pnl")):
            _prove(trade)
    return trades, left


def _fits_symbol(a: ClosedTrade, b: ClosedTrade) -> bool:
    one, two = a.value("symbol"), b.value("symbol")
    if one and two and not instruments.same_instrument(one, two):
        return False
    return not (a.direction and b.direction and a.direction != b.direction)


def fill_from_close(trade: ClosedTrade, position: instruments.ClosedPosition) -> bool:
    """The same close in the Balance history gives a trade what its own pictures do not show."""
    closed_at, exit_price = trade.time("exit_time"), trade.value("exit_price")
    if closed_at is None or exit_price is None or times_clash(closed_at, position.closed_at):
        return False
    if abs(exit_price - position.exit_price) > position.exit_price * Decimal("0.0001"):
        return False
    symbol, qty = trade.value("symbol"), trade.value("qty")
    if symbol and not instruments.same_instrument(symbol, position.symbol):
        return False
    if (trade.direction and trade.direction != position.direction) or (qty is not None and qty != position.qty):
        return False
    known = {"symbol": position.symbol, "side": "long" if position.direction > 0 else "short", "qty": position.qty,
             "entry_price": position.entry_price}
    for name, value in known.items():
        if trade.value(name) is None and value is not None:
            trade.settle(name, value)
    return True
