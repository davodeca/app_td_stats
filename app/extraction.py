"""Extraction contract, normalisation and the two-pass agreement check.

Pure Python: no database, no HTTP. The model only ever transcribes text; every
number is parsed and compared here. Numeric cells travel as *strings* so a
digit is never rounded or reformatted on its way out of the model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

# The cells read from each History row. stop_price, take_profit, stop_loss and
# placing_time are optional: many captures do not show those columns, and they
# only feed the risk figures of the trade breakdown, never the score.
FIELDS = (
    "symbol", "side", "order_type", "qty", "limit_price", "stop_price", "fill_price",
    "take_profit", "stop_loss", "commission", "pnl", "status", "placing_time",
    "closing_time", "order_id",
)
NUMERIC_FIELDS = frozenset({
    "qty", "limit_price", "stop_price", "fill_price", "take_profit", "stop_loss", "commission", "pnl",
})
TIME_FIELDS = frozenset({"placing_time", "closing_time"})
# Columns a capture may simply not show: an empty reading there is no evidence either way.
OPTIONAL_COLUMNS = frozenset({"limit_price", "stop_price", "take_profit", "stop_loss", "placing_time"})
REQUIRED_FIELDS = ("symbol", "side", "qty", "fill_price", "closing_time")
ACCOUNT_FIELDS = ("balance", "equity")
CONFIDENCE_FLOOR = 0.9

AGREED = "agreed"
NEEDS_REVIEW = "needs_review"

# ---------------------------------------------------------------------------
# What we ask the model for
# ---------------------------------------------------------------------------

EXTRACTION_INSTRUCTION = """You are transcribing a screenshot of the TradingView trading panel.
You are a transcriber, not an analyst. Follow every rule exactly.

RULES
1. Transcribe every character EXACTLY as shown, including signs, decimal points and
   thousands separators. Do not round, infer, correct or tidy anything.
2. Compute nothing. No P&L, no totals, no percentages, no averages. Only copy a value
   that is printed in the image. Never derive a value that is not visible.
3. If a cell is unreadable, blurred, or cut off by the edge of the image, return null
   for it with confidence 0. Guessing is a failure; null is a success.
4. If a cell is visibly empty or shows a dash, or its column does not exist in the
   image at all, return null with confidence 1.
5. Give a confidence between 0 and 1 for every field: how certain you are that each
   character is transcribed correctly.
6. headers_seen: list the column headers (or field labels) actually printed in the
   image, exactly as written, left to right. If none are visible, return an empty list.
7. cut_off_top / cut_off_bottom: true if the table visibly continues beyond the top
   or bottom edge of the image, or a row is only partly visible there.
8. screen_type: "order_history" for the History / Order History table of orders,
   "account_summary" for the Account Summary (balance, equity), "balance_history" for the
   Balance History tab (balance before and after each change, no order details),
   otherwise "other".
9. rows: one object per table row in an order_history screen, top to bottom, including
   cancelled and rejected orders. Use an empty list for other screens.
   pnl is only for a P&L / Profit column that is printed in the table; null otherwise.
   stop_price, take_profit, stop_loss and placing_time are only for columns printed as
   Stop Price, Take Profit, Stop Loss and Placing Time; null when the column is absent or
   the cell is empty. Never put a fill price, limit price or closing time in them.
10. account: for an account_summary screen, copy "balance" (Account Balance) and
   "equity" exactly as printed. Use null values for other screens.
"""

SECOND_READER_NOTE = (
    "You are the second, independent reader of this image. Read each cell from the "
    "pixels yourself, character by character.\n\n"
)


def _nullable(type_: str) -> dict:
    return {"type": type_, "nullable": True}


def response_schema() -> dict:
    """Gemini structured-output schema (OpenAPI subset). Numbers are strings on purpose."""
    row_props: dict[str, Any] = {name: _nullable("STRING") for name in FIELDS}
    row_props["confidence"] = {
        "type": "OBJECT",
        "properties": {name: {"type": "NUMBER"} for name in FIELDS},
        "required": list(FIELDS),
    }
    account_props: dict[str, Any] = {name: _nullable("STRING") for name in ACCOUNT_FIELDS}
    account_props["confidence"] = {
        "type": "OBJECT",
        "properties": {name: {"type": "NUMBER"} for name in ACCOUNT_FIELDS},
        "required": list(ACCOUNT_FIELDS),
    }
    return {
        "type": "OBJECT",
        "properties": {
            "screen_type": {
                "type": "STRING", "enum": ["order_history", "account_summary", "balance_history", "other"],
            },
            "headers_seen": {"type": "ARRAY", "items": {"type": "STRING"}},
            "cut_off_top": {"type": "BOOLEAN"},
            "cut_off_bottom": {"type": "BOOLEAN"},
            "rows": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": row_props,
                    "required": list(FIELDS) + ["confidence"],
                },
            },
            "account": {
                "type": "OBJECT",
                "properties": account_props,
                "required": list(ACCOUNT_FIELDS) + ["confidence"],
            },
        },
        "required": ["screen_type", "headers_seen", "cut_off_top", "cut_off_bottom", "rows", "account"],
    }


# ---------------------------------------------------------------------------
# Normalisation: text exactly as printed -> comparable Python values
# ---------------------------------------------------------------------------

class Unparseable(ValueError):
    """The cell had content, but not content we can read as this field."""


_EMPTY = {"", "-", "–", "—", "−", "n/a", "none", "null"}
_SPACES = dict.fromkeys(map(ord, "    "), " ")
_PLAIN = re.compile(r"^[+-]?\d+(\.\d+)?$")
_COMMA_GROUPED = re.compile(r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$")
_SPACE_GROUPED = re.compile(r"^[+-]?\d{1,3}( \d{3})+(\.\d+)?$")
_CURRENCY = re.compile(r"^([+-]?)\s*[$€£]?\s*(.*?)\s*(?:USD|USDT|EUR|GBP)?$", re.IGNORECASE)

TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M",
    "%d %b %Y %H:%M:%S", "%d %b %Y %H:%M", "%b %d, %Y %H:%M:%S", "%b %d, %Y %H:%M",
    "%d %b '%y %H:%M:%S", "%d %b '%y %H:%M",
)


def _clean(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    text = str(raw).translate(_SPACES).strip()
    return None if text.lower() in _EMPTY else text


def parse_number(raw: Any) -> Optional[Decimal]:
    """'1,234.50' -> Decimal('1234.50'). Ambiguous shapes raise instead of guessing.

    A lone comma ("1,5") is refused: it could be a decimal comma or a typo, and a
    wrong guess here would be a silently wrong number.
    """
    text = _clean(raw)
    if text is None:
        return None
    text = text.replace("−", "-")
    sign, body = _CURRENCY.match(text).groups()
    text = sign + body
    if _COMMA_GROUPED.match(text):
        text = text.replace(",", "")
    elif _SPACE_GROUPED.match(text):
        text = text.replace(" ", "")
    if not _PLAIN.match(text):
        raise Unparseable(f"not a number: {raw!r}")
    try:
        return Decimal(text)
    except InvalidOperation as exc:  # pragma: no cover - guarded by the regex
        raise Unparseable(str(exc)) from exc


def parse_time(raw: Any) -> Optional[datetime]:
    text = _clean(raw)
    if text is None:
        return None
    text = " ".join(text.split())
    for fmt in TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise Unparseable(f"unrecognised date/time: {raw!r}")


def normalise(field_name: str, raw: Any) -> Any:
    """Return the comparable value for one cell, or None when the cell is empty.

    Raises Unparseable when the cell has content that does not fit the field.
    Times are returned as ISO strings so results stay JSON-serialisable.
    """
    if field_name in NUMERIC_FIELDS or field_name in ACCOUNT_FIELDS:
        return parse_number(raw)
    if field_name in TIME_FIELDS:
        parsed = parse_time(raw)
        return parsed.isoformat(timespec="seconds") if parsed else None
    text = _clean(raw)
    if text is None:
        return None
    text = " ".join(text.split())
    if field_name == "symbol":
        return text.upper()
    if field_name in ("side", "order_type", "status"):
        return text.lower()
    return text  # order_id


# ---------------------------------------------------------------------------
# Two-pass agreement
# ---------------------------------------------------------------------------

@dataclass
class FieldResult:
    value: Any = None  # accepted (or proposed, when flagged) normalised value
    status: str = AGREED
    reason: Optional[str] = None  # why it needs review
    candidates: list = field(default_factory=list)  # distinct readings, for display
    confidence: float = 1.0

    @property
    def flagged(self) -> bool:
        return self.status == NEEDS_REVIEW

    def flag(self, reason: str) -> None:
        if not self.flagged:
            self.status, self.reason = NEEDS_REVIEW, reason


@dataclass
class RowResult:
    fields: dict[str, FieldResult]
    capture_ids: list[int] = field(default_factory=list)

    def value(self, name: str) -> Any:
        return self.fields[name].value

    def accepted(self, name: str) -> Any:
        """The value only if both passes agreed on it; None for anything flagged."""
        result = self.fields[name]
        return None if result.flagged else result.value

    @property
    def flagged(self) -> bool:
        return any(f.flagged for f in self.fields.values())


@dataclass
class ImageResult:
    screen_type: str
    headers_seen: list[str]
    cut_off_top: bool
    cut_off_bottom: bool
    rows: list[RowResult]
    account: dict[str, FieldResult]
    notes: list[str] = field(default_factory=list)


def _confidence(container: Any, name: str) -> float:
    try:
        return max(0.0, min(1.0, float((container or {}).get("confidence", {}).get(name, 0))))
    except (TypeError, ValueError, AttributeError):
        return 0.0


def compare_field(name: str, raw1: Any, conf1: float, raw2: Any, conf2: float) -> FieldResult:
    """Compare one cell across the two passes. Never picks a winner, never averages."""
    readings, unreadable = [], False
    for raw in (raw1, raw2):
        try:
            readings.append(normalise(name, raw))
        except Unparseable:
            readings.append(None)
            unreadable = True
    confidence = min(conf1, conf2)
    candidates = []
    for reading in readings:
        if reading is not None and reading not in candidates:
            candidates.append(reading)

    if unreadable:
        return FieldResult(None, NEEDS_REVIEW, "unreadable", candidates, confidence)
    if readings[0] != readings[1]:
        return FieldResult(None, NEEDS_REVIEW, "disagree", candidates, confidence)
    if confidence < CONFIDENCE_FLOOR:
        # Both passes say the same thing but at least one was unsure. The agreed
        # reading is offered, and a human has to confirm it.
        return FieldResult(readings[0], NEEDS_REVIEW, "low_confidence", candidates, confidence)
    return FieldResult(readings[0], AGREED, None, candidates, confidence)


def _lone_field(name: str, raw: Any, conf: float) -> FieldResult:
    """A cell seen by only one pass (the other pass has no such row)."""
    try:
        value = normalise(name, raw)
    except Unparseable:
        value = None
    else:
        if value is None and name in OPTIONAL_COLUMNS:
            return FieldResult()  # an empty optional cell: nothing to confirm
    return FieldResult(None, NEEDS_REVIEW, "unpaired_row", [] if value is None else [value], 0.0)


def _pair_rows(rows1: list[dict], rows2: list[dict]) -> list[tuple[Optional[dict], Optional[dict]]]:
    """Align rows of the two passes: by order id where both have it, else by position."""
    def order_id(row: dict) -> Optional[str]:
        try:
            return normalise("order_id", row.get("order_id"))
        except Unparseable:
            return None

    ids2: dict[str, int] = {}
    for index, row in enumerate(rows2):
        oid = order_id(row)
        if oid is not None:
            ids2[oid] = -1 if oid in ids2 else index  # -1: ambiguous, do not use

    used2: set[int] = set()
    partner: dict[int, int] = {}
    seen1: set[str] = set()
    for index, row in enumerate(rows1):
        oid = order_id(row)
        if oid is None or oid in seen1:
            continue
        seen1.add(oid)
        match = ids2.get(oid, -1)
        if match >= 0 and match not in used2:
            partner[index] = match
            used2.add(match)

    free2 = [i for i in range(len(rows2)) if i not in used2]
    pairs: list[tuple[Optional[dict], Optional[dict]]] = []
    for index, row in enumerate(rows1):
        if index in partner:
            pairs.append((row, rows2[partner[index]]))
        elif free2:
            pairs.append((row, rows2[free2.pop(0)]))
        else:
            pairs.append((row, None))
    pairs.extend((None, rows2[i]) for i in free2)
    return pairs


# Which printed header vouches for which field. Exact names after lower-casing
# and stripping punctuation; "contains" is only used for multi-word phrases.
HEADER_NAMES: dict[str, tuple[str, ...]] = {
    "symbol": ("symbol", "instrument", "ticker"),
    "side": ("side",),
    "order_type": ("type", "order type"),
    "qty": ("qty", "quantity", "size", "filled qty"),
    "limit_price": ("limit price", "limit"),
    "stop_price": ("stop price", "stop"),
    "fill_price": ("fill price", "avg fill price", "filled price", "avg price", "price"),
    "take_profit": ("take profit", "tp", "profit target"),
    "stop_loss": ("stop loss", "sl"),
    "commission": ("commission", "fee", "fees"),
    "pnl": ("p&l", "pnl", "p/l", "profit", "realized p&l", "net p&l"),
    "status": ("status",),
    "placing_time": ("placing time", "place time", "placed", "created", "creation time"),
    "closing_time": ("closing time", "close time", "time", "update time", "date"),
    "order_id": ("order id", "id"),
}


def _header_key(text: str) -> str:
    return " ".join(re.sub(r"[.:]", "", str(text).lower()).split())


def fields_backed_by_headers(headers_seen: list[str]) -> set[str]:
    keys = {_header_key(h) for h in headers_seen}
    backed = set()
    for name, names in HEADER_NAMES.items():
        if any(n in keys or (" " in n and any(n in k for k in keys)) for n in names):
            backed.add(name)
    return backed


def compare_passes(pass1: dict, pass2: dict) -> ImageResult:
    """Merge two independent extractions of the same image, field by field."""
    notes: list[str] = []
    type1, type2 = pass1.get("screen_type"), pass2.get("screen_type")
    screen_type = type1 if type1 == type2 else "unknown"
    if screen_type == "unknown":
        notes.append("The two readings disagree on what kind of screen this is.")

    headers: list[str] = []
    for header in list(pass1.get("headers_seen") or []) + list(pass2.get("headers_seen") or []):
        if header and header not in headers:
            headers.append(header)

    rows: list[RowResult] = []
    rows1, rows2 = list(pass1.get("rows") or []), list(pass2.get("rows") or [])
    if len(rows1) != len(rows2):
        notes.append(
            f"The two readings found a different number of rows ({len(rows1)} and {len(rows2)})."
        )
    for row1, row2 in _pair_rows(rows1, rows2):
        results: dict[str, FieldResult] = {}
        for name in FIELDS:
            if all(row is None or name not in row for row in (row1, row2)):
                # Read before this field existed (a stored older reading): nothing was read,
                # which is not the same as a doubtful empty cell.
                results[name] = FieldResult()
            elif row1 is not None and row2 is not None:
                results[name] = compare_field(
                    name, row1.get(name), _confidence(row1, name), row2.get(name), _confidence(row2, name)
                )
            else:
                only = row1 if row1 is not None else row2
                results[name] = _lone_field(name, only.get(name), _confidence(only, name))
        rows.append(RowResult(results))

    # Column verification: a value is only trusted when its header was printed.
    if rows:
        backed = fields_backed_by_headers(headers)
        if not headers:
            notes.append("No column headers are visible in this capture, so every cell needs checking.")
        for row in rows:
            for name, result in row.fields.items():
                if result.value is not None and name not in backed:
                    result.flag("header_unverified")

    for row in rows:
        for name in REQUIRED_FIELDS:
            result = row.fields[name]
            if result.value is None:
                result.flag("missing")

    account: dict[str, FieldResult] = {}
    acct1, acct2 = pass1.get("account") or {}, pass2.get("account") or {}
    has_account = screen_type == "account_summary" or any(
        acct.get(name) is not None for acct in (acct1, acct2) for name in ACCOUNT_FIELDS
    )
    if has_account:
        for name in ACCOUNT_FIELDS:
            account[name] = compare_field(
                name, acct1.get(name), _confidence(acct1, name), acct2.get(name), _confidence(acct2, name)
            )

    return ImageResult(
        screen_type=screen_type,
        headers_seen=headers,
        cut_off_top=bool(pass1.get("cut_off_top")) or bool(pass2.get("cut_off_top")),
        cut_off_bottom=bool(pass1.get("cut_off_bottom")) or bool(pass2.get("cut_off_bottom")),
        rows=rows,
        account=account,
        notes=notes,
    )
