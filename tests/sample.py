"""Synthetic TradingView captures and the model readings that go with them.

There is no TradingView API and no real account to capture, so the fixtures
are drawn: dark trading-panel screenshots with a History table or an Account
Summary, plus the JSON a correct transcription of each would be. The same
functions build the committed fixtures (tests/fixtures/build_fixtures.py) and
the sample week used by scripts/e2e_sample.py.

Every number here is chosen so the week reconciles exactly:
    AAPL long  100 @ 228.40 -> 232.10   gross +370.00, net +369.00
    TSLA short  50 @ 348.00 -> 341.20   gross +340.00, net +339.00
    MSFT long   80 @ 421.00 -> 415.25   gross -460.00, net -461.00
    closed P&L +247.00, commission on the three opening fills 3.00
    equity 100,000.00 -> 100,244.00

Two of those trades were opened with a bracket, so a capture that shows the
Take Profit and Stop Loss columns (BRACKET_HEADERS) has their planned levels:
    AAPL long   stop 226.00, target 234.00   risk 2.40 x 100 = 240.00 (0.24%)
    TSLA short  stop 352.00, target 341.20   risk 4.00 x  50 = 200.00 (0.20%)
    MSFT long   no stop shown
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from app import extraction

PANEL_BG, ROW_LINE, TEXT, DIM = (19, 23, 34), (42, 46, 57), (209, 212, 220), (120, 123, 134)
BUY, SELL = (8, 153, 129), (242, 54, 69)

HEADERS = ["Symbol", "Side", "Type", "Qty", "Fill Price", "Commission", "Status", "Closing Time", "Order ID"]
BRACKET_HEADERS = HEADERS[:5] + ["Take Profit", "Stop Loss"] + HEADERS[5:]
COLUMN_WIDTH = {
    "Symbol": 146, "Side": 100, "Type": 130, "Qty": 100, "Fill Price": 180, "Take Profit": 150,
    "Stop Loss": 150, "Commission": 170, "Status": 150, "Closing Time": 330, "Order ID": 200,
}
WIDTH, HEIGHT = 1600, 900
ROW_HEIGHT = 72
TABLE_TOP = 150


@dataclass(frozen=True)
class Order:
    order_id: str
    symbol: str
    side: str
    order_type: str
    qty: str
    fill_price: Optional[str]
    commission: Optional[str]
    status: str
    day: int  # days after the week's Monday
    clock: str
    take_profit: Optional[str] = None  # bracket levels, printed on the order that opened
    stop_loss: Optional[str] = None

    def closing_time(self, monday: date) -> str:
        stamp = datetime.combine(monday + timedelta(days=self.day), time.fromisoformat(self.clock))
        return stamp.strftime("%Y-%m-%d %H:%M:%S")

    def cells(self, monday: date, headers: list[str] = HEADERS) -> list[str]:
        text = {
            "Symbol": self.symbol, "Side": self.side, "Type": self.order_type, "Qty": self.qty,
            "Fill Price": self.fill_price or "", "Take Profit": self.take_profit or "",
            "Stop Loss": self.stop_loss or "", "Commission": self.commission or "", "Status": self.status,
            "Closing Time": self.closing_time(monday), "Order ID": self.order_id,
        }
        return [text[header] for header in headers]


# Newest first, as the History tab lists them.
DAVID_ORDERS = [
    Order("2001234576", "AAPL", "Sell", "Market", "100", "232.10", "1.00", "Filled", 3, "15:30:12"),
    Order("2001234570", "TSLA", "Buy", "Limit", "50", "341.20", "1.00", "Filled", 3, "14:02:44"),
    Order("2001234561", "MSFT", "Sell", "Market", "80", "415.25", "1.00", "Filled", 2, "16:45:03"),
    Order("2001234555", "NVDA", "Buy", "Limit", "20", None, None, "Cancelled", 2, "11:20:00"),
    Order("2001234549", "TSLA", "Sell", "Limit", "50", "348.00", "1.00", "Filled", 1, "10:15:30",
          take_profit="341.20", stop_loss="352.00"),
    Order("2001234540", "MSFT", "Buy", "Market", "80", "421.00", "1.00", "Filled", 1, "09:47:18"),
    Order("2001234533", "AAPL", "Buy", "Market", "100", "228.40", "1.00", "Filled", 0, "14:31:07",
          take_profit="234.00", stop_loss="226.00"),
]
DAVID_START_EQUITY = "100,000.00"
DAVID_END_EQUITY = "100,244.00"

# The other player: one losing round trip, no commission. 200 x (139.80 - 141.25) = -290.00
RIVAL_ORDERS = [
    Order("3000000118", "AMD", "Sell", "Market", "200", "139.80", "0.00", "Filled", 2, "15:20:41"),
    Order("3000000112", "AMD", "Buy", "Market", "200", "141.25", "0.00", "Filled", 1, "11:05:09"),
]
RIVAL_END_EQUITY = "99,710.00"


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.load_default(size=size)


def _panel(tab: str, width: int = WIDTH) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("RGB", (width, HEIGHT), PANEL_BG)
    pen = ImageDraw.Draw(image)
    x = 24
    for name in ("Positions", "Orders", "History", "Account Summary", "Notifications log"):
        pen.text((x, 34), name, font=_font(24), fill=TEXT if name == tab else DIM)
        x += int(pen.textlength(name, font=_font(24))) + 48
    pen.line([(0, 84), (width, 84)], fill=ROW_LINE, width=1)
    return image, pen


def _column_x(headers: list[str]) -> list[int]:
    xs, x = [], 24
    for header in headers:
        xs.append(x)
        x += COLUMN_WIDTH[header]
    return xs


def render_history(orders: list[Order], monday: date, headers: list[str] = HEADERS) -> Image.Image:
    """A landscape phone screenshot of the History tab with its column headers."""
    xs = _column_x(headers)
    width = max(WIDTH, xs[-1] + 260)
    image, pen = _panel("History", width)
    for x, header in zip(xs, headers):
        pen.text((x, 104), header, font=_font(20), fill=DIM)
    pen.line([(0, TABLE_TOP - 8), (width, TABLE_TOP - 8)], fill=ROW_LINE, width=1)
    for index, order in enumerate(orders):
        y = TABLE_TOP + index * ROW_HEIGHT
        for header, x, text in zip(headers, xs, order.cells(monday, headers)):
            colour = TEXT
            if header == "Side":
                colour = BUY if order.side == "Buy" else SELL
            pen.text((x, y + 20), text, font=_font(24), fill=colour)
        pen.line([(0, y + ROW_HEIGHT - 1), (width, y + ROW_HEIGHT - 1)], fill=ROW_LINE, width=1)
    return image


def render_account(balance: str, equity: str, realized: str) -> Image.Image:
    """A screenshot of the Account Summary: label and value pairs."""
    image, pen = _panel("Account Summary")
    rows = [
        ("Account Balance", balance), ("Equity", equity), ("Realized P&L", realized),
        ("Unrealized P&L", "0.00"), ("Account Margin", "0.00"), ("Available Funds", equity),
        ("Orders Margin", "0.00"), ("Margin Buffer", "100.00%"),
    ]
    for index, (label, value) in enumerate(rows):
        y = TABLE_TOP - 30 + index * ROW_HEIGHT
        pen.text((24, y + 20), label, font=_font(24), fill=DIM)
        pen.text((520, y + 20), value, font=_font(24), fill=TEXT)
        pen.line([(0, y + ROW_HEIGHT - 1), (WIDTH, y + ROW_HEIGHT - 1)], fill=ROW_LINE, width=1)
    return image


def history_reading(
    orders: list[Order], monday: date, *, cut_off_top: bool = False, cut_off_bottom: bool = False,
    confidence: float = 0.99, headers: list[str] = HEADERS,
) -> dict:
    """What a correct transcription of render_history() looks like, in the response schema."""
    names = extraction.FIELDS
    rows = []
    for order in orders:
        row = dict.fromkeys(names)
        row.update({
            "symbol": order.symbol, "side": order.side, "order_type": order.order_type, "qty": order.qty,
            "fill_price": order.fill_price, "commission": order.commission,
            "status": order.status, "closing_time": order.closing_time(monday), "order_id": order.order_id,
        })
        if "Take Profit" in headers:
            row["take_profit"] = order.take_profit
        if "Stop Loss" in headers:
            row["stop_loss"] = order.stop_loss
        # An empty cell, or a column that is not on screen, is null with full confidence.
        row["confidence"] = {name: (1.0 if row[name] is None else confidence) for name in names}
        rows.append(row)
    return {
        "screen_type": "order_history", "headers_seen": list(headers),
        "cut_off_top": cut_off_top, "cut_off_bottom": cut_off_bottom, "rows": rows,
        "account": {"balance": None, "equity": None, "confidence": {"balance": 1.0, "equity": 1.0}},
    }


def account_reading(balance: str, equity: str, confidence: float = 0.99) -> dict:
    return {
        "screen_type": "account_summary",
        "headers_seen": ["Account Balance", "Equity", "Realized P&L", "Unrealized P&L"],
        "cut_off_top": False, "cut_off_bottom": False, "rows": [],
        "account": {"balance": balance, "equity": equity,
                    "confidence": {"balance": confidence, "equity": confidence}},
    }
