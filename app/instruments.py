"""What one point of price is worth, per contract, and reading a Balance History entry.

A share, a coin or a currency unit moves the account by its price change times the
quantity. A futures contract moves it by the price change times the quantity times its
point value: one Micro Nasdaq contract (MNQ) is worth 2 dollars a point, so 127 points
on 8 contracts is 2,032, not 1,016. TradingView prints the point value in each Balance
History entry ("point value: 2.000000"); the table below covers the contracts players
are likely to trade when only the orders were captured. Anything not in it counts 1.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

ONE = Decimal(1)

# Root symbol -> dollars (or the contract's currency) per point, per contract.
FUTURES_POINT_VALUE: dict[str, Decimal] = {k: Decimal(v) for k, v in {
    # US equity indices (CME, CBOT)
    "MNQ": "2", "NQ": "20", "MES": "5", "ES": "50", "M2K": "5", "RTY": "50", "MYM": "0.5", "YM": "5",
    # Energy (NYMEX)
    "MCL": "100", "CL": "1000", "QM": "500", "MNG": "1000", "NG": "10000", "RB": "42000", "HO": "42000",
    # Metals (COMEX)
    "MGC": "10", "GC": "100", "SIL": "1000", "SI": "5000", "MHG": "2500", "HG": "25000", "PL": "50",
    # Rates (CBOT)
    "ZT": "2000", "ZF": "1000", "ZN": "1000", "TN": "1000", "ZB": "1000", "UB": "1000",
    # Currencies (CME)
    "6E": "125000", "M6E": "12500", "6B": "62500", "M6B": "6250", "6J": "12500000", "6A": "100000",
    "M6A": "10000", "6C": "100000", "6S": "125000",
    # Crypto (CME)
    "BTC": "5", "MBT": "0.1", "ETH": "50", "MET": "0.1",
    # Grains (CBOT, quoted in cents)
    "ZC": "50", "ZS": "50", "ZW": "50",
    # Eurex
    "FDAX": "25", "FDXM": "5", "FDXS": "1", "FESX": "10",
}.items()}

# Root, then a contract month and year (H2027, Z26, Z6) or a continuous contract (1!, 2!).
_CONTRACT = re.compile(r"^([A-Z0-9]{1,4}?)(?:[FGHJKMNQUVXZ]\d{1,4}|\d{1,2}!)$")


def bare(symbol: str) -> str:
    """'CME_MINI:MNQH2027' -> 'MNQH2027': the ticker without its exchange."""
    return (symbol or "").rsplit(":", 1)[-1].strip().upper()


def root(symbol: str) -> Optional[str]:
    """The futures root of a contract symbol ('MNQH2027' -> 'MNQ'), or None for anything else."""
    match = _CONTRACT.match(bare(symbol))
    if match and match.group(1) in FUTURES_POINT_VALUE:
        return match.group(1)
    return None


def point_value(symbol: str) -> Decimal:
    found = root(symbol)
    return FUTURES_POINT_VALUE[found] if found else ONE


def same_instrument(a: str, b: str) -> bool:
    """A chart says BTCUSD where the order says BITSTAMP:BTCUSD: the same thing."""
    return bool(a and b) and bare(a) == bare(b)


# ---------------------------------------------------------------------------
# Balance History entries
# ---------------------------------------------------------------------------

# Anchored: "Commission for: Close long position for ..." repeats the whole text, and is not a close.
_CLOSE = re.compile(
    r"^\W*close\s+(?P<direction>long|short)\s+position\s+for\s+symbol\s+(?P<symbol>\S+)\s+at\s+price\s+"
    r"(?P<price>[\d.,]+)\s+for\s+(?P<qty>[\d.,]+)\s+units?"
    r"(?:.*?avg\s+price\s+was\s+(?P<avg>[\d.,]+))?"
    r"(?:.*?point\s+value:?\s+(?P<point>[\d.,]+))?",
    re.IGNORECASE | re.DOTALL,
)
_COMMISSION = re.compile(r"^\W*commission\s+for\W+", re.IGNORECASE)
# The entry's commission. No picture has shown this wording yet, so anything before "position" goes.
_ENTRY = re.compile(
    r"^(?!close\b).{0,40}?position\s+for\s+symbol\s+(?P<symbol>\S+)\s+at\s+price\s+(?P<price>[\d.,]+)\s+"
    r"for\s+(?P<qty>[\d.,]+)\s+units?", re.IGNORECASE,
)


@dataclass(frozen=True)
class ClosedPosition:
    """One closed position as the Balance History prints it."""
    symbol: str
    direction: int  # +1 a long was closed (by a sell), -1 a short (by a buy)
    qty: Decimal
    exit_price: Decimal
    entry_price: Optional[Decimal]  # the position's average price
    point_value: Optional[Decimal]
    realized: Decimal  # before commission: TradingView books commission as entries of its own
    closed_at: datetime
    commission: Optional[Decimal] = None  # of the closing order, from its own entry

    @property
    def closing_side(self) -> str:
        return "sell" if self.direction > 0 else "buy"

    @property
    def opening_side(self) -> str:
        return "buy" if self.direction > 0 else "sell"


def _number(text: Optional[str]) -> Optional[Decimal]:
    if not text:
        return None
    try:
        return Decimal(text.replace(",", "").rstrip("."))
    except ArithmeticError:
        return None


def _tidy(price: Optional[Decimal]) -> Optional[Decimal]:
    """An average price is printed with six decimals: 27747.500000 is 27747.50."""
    if price is None or price.as_tuple().exponent >= -2:
        return price
    short = price.normalize()
    return short if short.as_tuple().exponent < -2 else short.quantize(Decimal("0.01"))


def closed_position(action: str, realized: Decimal, closed_at: datetime) -> Optional[ClosedPosition]:
    """Read an Action text like 'Close long position for symbol CME_MINI:MNQH2027 at price 28154.75
    for 8 units. Position AVG Price was 28027.750000, ... point value: 2.000000'. None for any
    other entry (a commission, a deposit)."""
    match = _CLOSE.match(" ".join((action or "").split()))
    if match is None:
        return None
    price, qty = _number(match.group("price")), _number(match.group("qty"))
    if price is None or qty is None or qty <= 0:
        return None
    return ClosedPosition(
        symbol=match.group("symbol").rstrip(".,").upper(),
        direction=1 if match.group("direction").lower() == "long" else -1,
        qty=qty, exit_price=price, entry_price=_tidy(_number(match.group("avg"))),
        point_value=_number(match.group("point")), realized=realized, closed_at=closed_at,
    )


@dataclass(frozen=True)
class Fee:
    """A commission entry of the Balance History: what was charged, when, and for which order."""
    amount: Decimal
    at: datetime
    close: Optional[ClosedPosition] = None  # the closing order it belongs to
    symbol: str = ""  # else the opening order: its symbol, size and price
    qty: Decimal = Decimal(0)
    price: Decimal = Decimal(0)

    def is_for_close(self, position: ClosedPosition) -> bool:
        mine = self.close
        return mine is not None and (mine.symbol, mine.direction, mine.qty, mine.exit_price, mine.closed_at) == (
            position.symbol, position.direction, position.qty, position.exit_price, position.closed_at)

    def is_for_entry(self, position: ClosedPosition, qty: Decimal) -> bool:
        return self.close is None and self.at <= position.closed_at and self.qty == qty and (
            self.price == position.entry_price) and same_instrument(self.symbol, position.symbol)


def commission_fee(action: str, amount: Decimal, at: datetime) -> Optional[Fee]:
    """'Commission for: Close long position for symbol ...' -> the fee and its order. None for other entries."""
    text = " ".join((action or "").split())
    start = _COMMISSION.match(text)
    if start is None:
        return None
    rest = text[start.end():]
    close = closed_position(rest, Decimal(0), at)
    if close is not None:
        return Fee(abs(amount), at, close=close)
    entry = _ENTRY.match(rest)
    price, qty = (_number(entry.group("price")), _number(entry.group("qty"))) if entry else (None, None)
    if price is None or qty is None:
        return None
    return Fee(abs(amount), at, symbol=entry.group("symbol").rstrip(".,").upper(), qty=qty, price=price)
