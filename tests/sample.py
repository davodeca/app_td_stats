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
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

PANEL_BG, ROW_LINE, TEXT, DIM = (19, 23, 34), (42, 46, 57), (209, 212, 220), (120, 123, 134)
BUY, SELL = (8, 153, 129), (242, 54, 69)

HEADERS = ["Symbol", "Side", "Type", "Qty", "Fill Price", "Commission", "Status", "Closing Time", "Order ID"]
COLUMN_X = [24, 170, 270, 400, 500, 680, 850, 1000, 1330]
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

    def closing_time(self, monday: date) -> str:
        stamp = datetime.combine(monday + timedelta(days=self.day), time.fromisoformat(self.clock))
        return stamp.strftime("%Y-%m-%d %H:%M:%S")

    def cells(self, monday: date) -> list[str]:
        return [
            self.symbol, self.side, self.order_type, self.qty, self.fill_price or "", self.commission or "",
            self.status, self.closing_time(monday), self.order_id,
        ]


# Newest first, as the History tab lists them.
DAVID_ORDERS = [
    Order("2001234576", "AAPL", "Sell", "Market", "100", "232.10", "1.00", "Filled", 3, "15:30:12"),
    Order("2001234570", "TSLA", "Buy", "Limit", "50", "341.20", "1.00", "Filled", 3, "14:02:44"),
    Order("2001234561", "MSFT", "Sell", "Market", "80", "415.25", "1.00", "Filled", 2, "16:45:03"),
    Order("2001234555", "NVDA", "Buy", "Limit", "20", None, None, "Cancelled", 2, "11:20:00"),
    Order("2001234549", "TSLA", "Sell", "Limit", "50", "348.00", "1.00", "Filled", 1, "10:15:30"),
    Order("2001234540", "MSFT", "Buy", "Market", "80", "421.00", "1.00", "Filled", 1, "09:47:18"),
    Order("2001234533", "AAPL", "Buy", "Market", "100", "228.40", "1.00", "Filled", 0, "14:31:07"),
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


def _panel(tab: str) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("RGB", (WIDTH, HEIGHT), PANEL_BG)
    pen = ImageDraw.Draw(image)
    x = 24
    for name in ("Positions", "Orders", "History", "Account Summary", "Notifications log"):
        pen.text((x, 34), name, font=_font(24), fill=TEXT if name == tab else DIM)
        x += int(pen.textlength(name, font=_font(24))) + 48
    pen.line([(0, 84), (WIDTH, 84)], fill=ROW_LINE, width=1)
    return image, pen


def render_history(orders: list[Order], monday: date) -> Image.Image:
    """A landscape phone screenshot of the History tab with its column headers."""
    image, pen = _panel("History")
    for x, header in zip(COLUMN_X, HEADERS):
        pen.text((x, 104), header, font=_font(20), fill=DIM)
    pen.line([(0, TABLE_TOP - 8), (WIDTH, TABLE_TOP - 8)], fill=ROW_LINE, width=1)
    for index, order in enumerate(orders):
        y = TABLE_TOP + index * ROW_HEIGHT
        for column, (x, text) in enumerate(zip(COLUMN_X, order.cells(monday))):
            colour = TEXT
            if column == 1:
                colour = BUY if order.side == "Buy" else SELL
            pen.text((x, y + 20), text, font=_font(24), fill=colour)
        pen.line([(0, y + ROW_HEIGHT - 1), (WIDTH, y + ROW_HEIGHT - 1)], fill=ROW_LINE, width=1)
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
    confidence: float = 0.99,
) -> dict:
    """What a correct transcription of render_history() looks like, in the response schema."""
    names = ("symbol", "side", "order_type", "qty", "limit_price", "fill_price", "commission",
             "pnl", "status", "closing_time", "order_id")
    rows = []
    for order in orders:
        row = {
            "symbol": order.symbol, "side": order.side, "order_type": order.order_type, "qty": order.qty,
            "limit_price": None, "fill_price": order.fill_price, "commission": order.commission, "pnl": None,
            "status": order.status, "closing_time": order.closing_time(monday), "order_id": order.order_id,
        }
        # An empty cell, or a column that is not on screen, is null with full confidence.
        row["confidence"] = {name: (1.0 if row[name] is None else confidence) for name in names}
        rows.append(row)
    return {
        "screen_type": "order_history", "headers_seen": list(HEADERS),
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
