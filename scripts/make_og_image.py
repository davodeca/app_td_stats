"""Draw static/og.png, the picture a chat app shows when someone shares a TradeBattle link.

    venv\\Scripts\\python.exe scripts\\make_og_image.py [--font PATH] [--font-bold PATH]

1200 x 630, the size WhatsApp, iMessage, Telegram and X all accept. It uses the app's own
tokens (static/app.css): the zinc page, the violet mark, and two players' colours as two
lines racing. The lines are an illustration, not anyone's results, so they carry no numbers.
Run it again after changing the brand colours; the output is committed.
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "static" / "og.png"

W, H, S = 1200, 630, 2          # drawn at twice the size, then scaled down for smooth edges
BG = "#09090B"
SURFACE = "#131316"
BORDER = "#232328"
ZERO = "#34343B"
TEXT = "#F4F4F5"
DIM = "#A1A1AA"
ACCENT = "#7559D1"
SAND = "#E6BB76"
SKY = "#81C5E8"

FONT_GUESSES = {
    "regular": ["C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
    "bold": ["C:/Windows/Fonts/seguisb.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
}


def font(path: str | None, kind: str, size: int) -> ImageFont.FreeTypeFont:
    for candidate in ([path] if path else []) + FONT_GUESSES[kind]:
        if candidate and Path(candidate).exists():
            return ImageFont.truetype(candidate, size * S)
    raise SystemExit(f"No {kind} font found; pass --font{'-bold' if kind == 'bold' else ''} PATH")


def race(lift: float, hump: float, ripple: float, phase: float) -> list[float]:
    """A smooth, made-up equity line from 0: a drift, one broad hump, a small ripple."""
    points = []
    for i in range(61):
        t = i / 60
        points.append(lift * t + hump * math.sin(math.pi * t) ** 2
                      + ripple * math.sin(t * math.pi * 4 + phase) * t)
    return points


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--font", help="a regular-weight TTF (default: Segoe UI or DejaVu Sans)")
    parser.add_argument("--font-bold", help="a semibold or bold TTF")
    args = parser.parse_args()

    img = Image.new("RGB", (W * S, H * S), BG)
    d = ImageDraw.Draw(img)
    pad = 80 * S

    # The mark and the name, as in the top bar.
    title = font(args.font_bold, "bold", 72)
    sub = font(args.font, "regular", 32)
    mark = 30 * S
    top = 92 * S
    title_box = d.textbbox((0, 0), "TradeBattle", font=title)
    title_h = title_box[3] - title_box[1]
    d.rounded_rectangle((pad, top + (title_h - mark) // 2 + title_box[1],
                         pad + mark, top + (title_h - mark) // 2 + title_box[1] + mark),
                        radius=8 * S, fill=ACCENT)
    d.text((pad + mark + 24 * S, top), "TradeBattle", font=title, fill=TEXT)
    d.text((pad, top + title_h + 44 * S), "A weekly trading competition among friends",
           font=sub, fill=DIM)

    # The card with two lines racing, crossing once.
    card = (pad, 300 * S, W * S - pad, H * S - 64 * S)
    d.rounded_rectangle(card, radius=24 * S, fill=SURFACE, outline=BORDER, width=2 * S)
    left, right = card[0] + 48 * S, card[2] - 64 * S
    zero_y = card[3] - 72 * S
    d.line((left, zero_y, right, zero_y), fill=ZERO, width=2 * S)
    span = zero_y - (card[1] + 44 * S)
    # Sky leads through the middle of the week; sand overtakes near the end.
    for colour, values in ((SKY, race(0.62, 0.34, 0.04, 0.0)), (SAND, race(0.9, -0.12, 0.05, 1.5))):
        xy = [(left + (right - left) * i / (len(values) - 1), zero_y - span * v)
              for i, v in enumerate(values)]
        d.line(xy, fill=colour, width=5 * S, joint="curve")
        x, y = xy[-1]
        r = 9 * S
        d.ellipse((x - r, y - r, x + r, y + r), fill=colour)

    img.resize((W, H), Image.LANCZOS).save(OUT, optimize=True)
    print(f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
