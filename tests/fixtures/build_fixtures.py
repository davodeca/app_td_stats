"""Regenerate the committed fixtures in this folder.

    venv\\Scripts\\python.exe tests\\fixtures\\build_fixtures.py

Images are synthetic TradingView captures (see tests/sample.py). The *.passN.json
files are extraction results in the exact response schema: what each of the two
model passes returned for the image of the same name. Several are deliberately
wrong, because the tests are about catching wrong readings:

    history_1.pass2          disagrees with pass 1 on one fill price, and is
                             unsure about one quantity
    history_1_misread.pass*  both passes misread the same digit (232.10 -> 282.10),
                             so only the reconciliation check can catch it
    history_pnl.pass*        a capture with a P&L column where one quantity is
                             misread identically by both passes (check 1)
"""
from __future__ import annotations

import copy
import json
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from PIL import Image, ImageDraw  # noqa: E402

from tests import sample  # noqa: E402

MONDAY = date(2026, 11, 9)


def write_json(name: str, data: dict) -> None:
    (HERE / name).write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")


def main() -> None:
    orders = sample.DAVID_ORDERS
    first, second = orders[:5], orders[3:]  # two scroll positions sharing two rows

    sample.render_history(first, MONDAY).save(HERE / "history_1.png")
    sample.render_history(second, MONDAY).save(HERE / "history_2.png")
    sample.render_account(sample.DAVID_END_EQUITY, sample.DAVID_END_EQUITY, "247.00").save(HERE / "account_summary.png")
    sample.render_history(first, MONDAY).resize((800, 450)).save(HERE / "too_small.png")

    # Not a table: a smooth photo-like gradient with a few soft shapes.
    photo = Image.new("RGB", (1200, 900))
    pen = ImageDraw.Draw(photo)
    for y in range(900):
        pen.line([(0, y), (1200, y)], fill=(40 + y // 9, 70 + y // 12, 110 + y // 10))
    pen.ellipse([150, 200, 520, 570], fill=(196, 160, 96))
    pen.ellipse([700, 380, 1080, 760], fill=(64, 110, 84))
    photo.save(HERE / "not_a_table.png")

    reading_1 = sample.history_reading(first, MONDAY, cut_off_bottom=True)
    reading_2 = sample.history_reading(second, MONDAY, cut_off_top=True)
    write_json("history_1.pass1.json", reading_1)
    write_json("history_2.pass1.json", reading_2)
    write_json("history_2.pass2.json", reading_2)

    uncertain = copy.deepcopy(reading_1)
    uncertain["rows"][2]["fill_price"] = "415.26"  # MSFT sell: pass 1 read 415.25
    uncertain["rows"][0]["confidence"]["qty"] = 0.62  # AAPL sell: same digits, low confidence
    write_json("history_1.pass2.json", uncertain)

    misread = copy.deepcopy(reading_1)
    misread["rows"][0]["fill_price"] = "282.10"  # AAPL sell: really 232.10
    write_json("history_1_misread.pass1.json", misread)
    write_json("history_1_misread.pass2.json", misread)

    with_pnl = sample.history_reading(orders, MONDAY)
    with_pnl["headers_seen"] = sample.HEADERS + ["P&L"]
    for row, pnl in zip(with_pnl["rows"], ["369.00", "339.00", "-461.00", None, None, None, None]):
        row["pnl"] = pnl
        row["confidence"]["pnl"] = 0.99 if pnl else 1.0
    with_pnl["rows"][2]["qty"] = "60"  # MSFT sell: really 80, and the P&L column says -461.00
    write_json("history_pnl.pass1.json", with_pnl)
    write_json("history_pnl.pass2.json", with_pnl)

    account = sample.account_reading(sample.DAVID_END_EQUITY, sample.DAVID_END_EQUITY)
    write_json("account_summary.pass1.json", account)
    write_json("account_summary.pass2.json", account)
    print("wrote", ", ".join(sorted(p.name for p in HERE.iterdir() if p.suffix in (".png", ".json"))))


if __name__ == "__main__":
    main()
