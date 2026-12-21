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
TIME_FIELDS = frozenset({"placing_time", "closing_time", "time"})
# Columns a capture may simply not show: an empty reading there is no evidence either way.
OPTIONAL_COLUMNS = frozenset({"limit_price", "stop_price", "take_profit", "stop_loss", "placing_time"})
REQUIRED_FIELDS = ("symbol", "side", "qty", "fill_price", "closing_time")
ACCOUNT_FIELDS = ("balance", "equity")
# A Balance History entry: one change of the balance. A closed position's entry carries its realised
# P&L (with the instrument's point value already applied) and an Action text naming the trade.
BALANCE_FIELDS = ("time", "balance_before", "balance_after", "realized_pnl", "action")
# A position drawn on a chart: its size and entry, and the stop-loss and take-profit lines with the
# money each label shows. Read for the plan behind a trade (risk, reward), never for the score.
CHART_FIELDS = ("qty", "entry_price", "open_pnl", "stop_price", "stop_pnl", "target_price", "target_pnl")
CHART_HEAD_FIELDS = ("symbol", "timeframe")
MONEY_FIELDS = frozenset({
    "balance_before", "balance_after", "realized_pnl", "entry_price", "open_pnl", "stop_pnl",
    "target_price", "target_pnl",
})
CONFIDENCE_FLOOR = 0.9

AGREED = "agreed"
NEEDS_REVIEW = "needs_review"

# ---------------------------------------------------------------------------
# What we ask the model for
# ---------------------------------------------------------------------------

EXTRACTION_INSTRUCTION = """You are transcribing a screenshot from TradingView: its trading panel (desktop or the phone app),
or a price chart.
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
8. screen_type: "order_history" for the History / Order History list of orders,
   "account_summary" for the Account Summary (balance, equity) with no order list,
   "balance_history" for the Balance History tab (balance before and after each change),
   "chart" for a price chart (candles or lines against a price axis), otherwise "other".
9. rows: one object per order in an order_history screen, top to bottom, including
   cancelled and rejected orders. Use an empty list for other screens.
   On the phone each order is a card: the symbol at the top of the card, then lines of
   label and value (Side, Type, Quantity, Limit Price, Fill Price, Status, ...). Each card is
   one row, each label is that row's column header, and the symbol at the top of the card is
   the row's symbol. A label a card does not print is a column that does not exist for that
   row: null with confidence 1 (rule 4), not an unreadable cell. A bracket order (an entry
   with its stop-loss and take-profit) is listed as separate orders: list each one as printed.
   pnl is only for a P&L / Profit column that is printed in the table; null otherwise.
   stop_price, take_profit, stop_loss and placing_time are only for columns printed as
   Stop Price, Take Profit, Stop Loss and Placing Time; null when the column is absent or
   the cell is empty. Never put a fill price, limit price or closing time in them.
10. account: on ANY screen that prints them, copy "balance" (the account balance; on the
   phone it is the amount next to the account name at the top) and "equity" (labelled Equity)
   exactly as printed. Use null for a value that is not printed.
11. balance_rows: for a balance_history screen, one object per entry, top to bottom: time,
   balance_before, balance_after, realized_pnl (with its sign, as printed) and action (the
   whole Action text, word for word, even when it wraps over several lines). Empty list for
   other screens.
12. chart: for a chart screen, symbol is the ticker printed on the chart (for example BTCUSD),
   not its long name, and timeframe as printed (for example 1h). positions: one object per
   position drawn on the chart. A position is drawn as three horizontal lines, each with a
   label on the line and a price tag on the right-hand price axis at the line's height:
   - the position line: its label shows the size and the open P&L. qty is that size with its
     sign (a short position is negative: the label may show a minus sign or the word Short);
     open_pnl is that P&L; entry_price is the price tag at this line's height.
   - the stop-loss line (labelled SL or Stop loss): stop_price is its price tag, stop_pnl the
     money on its label (a loss, negative).
   - the take-profit line (labelled TP or Take profit): target_price is its price tag,
     target_pnl the money on its label (a gain, positive).
   On the phone app the stop and target lines are not labelled SL or TP: every label shows a
   size and an amount. The position line's label has the size in a filled box (with a minus
   sign for a short) and the open P&L; the stop and target labels are outlined, with the size
   unsigned and the amount reaching that line would make: negative on the stop, positive on
   the target. Each line's price is the tag on the price axis at exactly that line's height,
   joined to its label by the same line; the axis also carries coloured tags of indicators and
   of the last price (often with a countdown under it), which belong to none of these lines.
   Never take a price from a label's text or the size as a price. For a long, the stop is
   below the entry and the target above; for a short, the other way round. null for a line
   that is not drawn. For other screens: symbol and timeframe null, positions empty.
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
                "type": "STRING", "enum": ["order_history", "account_summary", "balance_history", "chart", "other"],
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
            "balance_rows": {"type": "ARRAY", "items": _with_confidence(BALANCE_FIELDS)},
            "chart": {
                "type": "OBJECT",
                "properties": {
                    **_with_confidence(CHART_HEAD_FIELDS)["properties"],
                    "positions": {"type": "ARRAY", "items": _with_confidence(CHART_FIELDS)},
                },
                "required": list(CHART_HEAD_FIELDS) + ["confidence", "positions"],
            },
        },
        "required": [
            "screen_type", "headers_seen", "cut_off_top", "cut_off_bottom", "rows", "account", "balance_rows", "chart",
        ],
    }


def _with_confidence(names: tuple[str, ...]) -> dict:
    """An object of nullable strings, one per name, and a confidence for each."""
    props: dict[str, Any] = {name: _nullable("STRING") for name in names}
    props["confidence"] = {
        "type": "OBJECT", "properties": {name: {"type": "NUMBER"} for name in names}, "required": list(names),
    }
    return {"type": "OBJECT", "properties": props, "required": list(names) + ["confidence"]}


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
    if field_name in NUMERIC_FIELDS or field_name in ACCOUNT_FIELDS or field_name in MONEY_FIELDS:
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
    return text  # order_id, action, timeframe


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
    balance_rows: list[dict[str, FieldResult]] = field(default_factory=list)
    chart: Optional["ChartResult"] = None


@dataclass
class ChartResult:
    symbol: FieldResult
    timeframe: FieldResult
    positions: list[dict[str, FieldResult]]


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


# Cells that may simply be absent from a row: on the phone a card prints only the labels its
# order has. When both readers return nothing there and at least one of them is sure the cell
# is empty, there is nothing to confirm. Two unsure empty readings still go to the player.
EMPTY_ALLOWED = OPTIONAL_COLUMNS | {"pnl", "commission", "status", "order_id"}


def _empty_is_agreed(name: str, result: FieldResult, conf1: float, conf2: float) -> bool:
    return (
        name in EMPTY_ALLOWED and result.flagged and result.reason == "low_confidence"
        and result.value is None and not result.candidates and max(conf1, conf2) >= CONFIDENCE_FLOOR
    )


def compare_records(
    names: tuple[str, ...], records1: list[dict], records2: list[dict], key: Optional[str] = None,
) -> tuple[list[dict[str, FieldResult]], Optional[str]]:
    """Compare lists of records that are not orders (Balance History entries, chart positions).

    Pairs by `key` (a time) where both have it, else by position. A record only one reader saw is
    kept with every value flagged, so nothing from it is used unconfirmed. Returns the records and
    a note when the readers found a different number of them.
    """
    def keyed(record: dict) -> Any:
        try:
            return normalise(key, record.get(key)) if key else None
        except Unparseable:
            return None

    pairs: list[tuple[Optional[dict], Optional[dict]]] = []
    left = list(records2)
    for record in records1:
        match = next((r for r in left if key and keyed(r) is not None and keyed(r) == keyed(record)), None)
        if match is None and left and not key:
            match = left[0]
        if match is not None:
            left.remove(match)
        pairs.append((record, match))
    if key:  # unmatched by time: pair what is left in order
        loose = [i for i, (_, b) in enumerate(pairs) if b is None]
        for i in loose:
            if left:
                pairs[i] = (pairs[i][0], left.pop(0))
    pairs.extend((None, r) for r in left)

    out: list[dict[str, FieldResult]] = []
    for one, two in pairs:
        fields: dict[str, FieldResult] = {}
        for name in names:
            if one is not None and two is not None:
                fields[name] = compare_field(name, one.get(name), _confidence(one, name), two.get(name), _confidence(two, name))
            else:
                only = one if one is not None else two
                try:
                    value = normalise(name, only.get(name))
                except Unparseable:
                    value = None
                fields[name] = FieldResult(None, NEEDS_REVIEW, "unpaired_row", [] if value is None else [value], 0.0)
        out.append(fields)
    note = None
    if len(records1) != len(records2):
        note = f"The two readings found a different number of entries ({len(records1)} and {len(records2)})."
    return out, note


def compare_chart(chart1: Any, chart2: Any) -> Optional[ChartResult]:
    chart1, chart2 = chart1 or {}, chart2 or {}
    if not isinstance(chart1, dict) or not isinstance(chart2, dict):
        return None
    if not (chart1.get("positions") or chart2.get("positions") or chart1.get("symbol") or chart2.get("symbol")):
        return None
    head = {
        name: compare_field(name, chart1.get(name), _confidence(chart1, name), chart2.get(name), _confidence(chart2, name))
        for name in CHART_HEAD_FIELDS
    }
    positions, _ = compare_records(CHART_FIELDS, list(chart1.get("positions") or []), list(chart2.get("positions") or []))
    return ChartResult(head["symbol"], head["timeframe"], positions)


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
                conf1, conf2 = _confidence(row1, name), _confidence(row2, name)
                results[name] = compare_field(name, row1.get(name), conf1, row2.get(name), conf2)
                if _empty_is_agreed(name, results[name], conf1, conf2):
                    results[name] = FieldResult()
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
                # The symbol needs no header: on the phone it heads each order's card unlabelled.
                if result.value is not None and name not in backed and name != "symbol":
                    result.flag("header_unverified")

    for row in rows:
        for name in REQUIRED_FIELDS:
            result = row.fields[name]
            if result.value is None:
                result.flag("missing")

    balance_rows: list[dict[str, FieldResult]] = []
    if screen_type == "balance_history":
        balance_rows, note = compare_records(
            BALANCE_FIELDS, list(pass1.get("balance_rows") or []), list(pass2.get("balance_rows") or []), key="time",
        )
        if note:
            notes.append(note)
    chart = compare_chart(pass1.get("chart"), pass2.get("chart")) if screen_type == "chart" else None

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
        balance_rows=balance_rows,
        chart=chart,
    )
