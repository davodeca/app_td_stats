"""Draw the app icons into static/icons/. Run once; the PNGs are committed.

The mark is the scoreboard itself: two bars in the two player colours on the
page background, standing on a baseline. Colours are the design tokens from
static/app.css.

    venv\\Scripts\\python.exe scripts\\make_icons.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

BG, SURFACE, BORDER = "#09090B", "#131316", "#34343B"
P1, P2 = "#E6BB76", "#81C5E8"
OUT = Path(__file__).resolve().parent.parent / "static" / "icons"


def draw(size: int, inset: float) -> Image.Image:
    """`inset` is the margin around the mark as a fraction of the icon (larger for maskable)."""
    scale = 4  # draw big, downsample for clean edges
    s = size * scale
    image = Image.new("RGB", (s, s), BG)
    pen = ImageDraw.Draw(image)
    left, right = s * inset, s * (1 - inset)
    top, base = s * inset, s * (1 - inset)
    width = right - left
    bar = width * 0.34
    gap = width * 0.12
    x1 = left + (width - 2 * bar - gap) / 2
    x2 = x1 + bar + gap
    height = base - top
    radius = bar * 0.22  # soft corners, like the cards
    pen.rounded_rectangle([x1, top + height * 0.08, x1 + bar, base], radius, fill=P1, corners=(True, True, False, False))
    pen.rounded_rectangle([x2, top + height * 0.42, x2 + bar, base], radius, fill=P2, corners=(True, True, False, False))
    line = max(scale, round(s * 0.012))
    pen.rounded_rectangle([left, base, right, base + line], line / 2, fill=BORDER)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    draw(180, 0.20).save(OUT / "icon-180.png")
    draw(192, 0.20).save(OUT / "icon-192.png")
    draw(512, 0.20).save(OUT / "icon-512.png")
    draw(512, 0.28).save(OUT / "icon-512-maskable.png")
    draw(32, 0.14).save(OUT / "favicon-32.png")
    draw(64, 0.14).save(OUT / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    print("wrote", ", ".join(sorted(p.name for p in OUT.iterdir())))


if __name__ == "__main__":
    main()
