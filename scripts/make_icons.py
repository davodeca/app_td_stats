"""Draw the app icons into static/icons/. Run once; the PNGs are committed.

The mark is the scoreboard itself: two players' bars, rising, in their colours (sky, then
sand overtaking) on the app's Graphite, lit softly from above. Capsule bars with a gentle
tone from top to bottom; no baseline, no outline. Colours follow the tokens in
static/app.css. The Android app's launcher icon (android/) draws the same mark.

    venv\\Scripts\\python.exe scripts\\make_icons.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageColor, ImageDraw

BG_TOP, BG_BOTTOM = "#2C2C31", "#0F0F12"  # Graphite, a little lighter at the top
SKY = ("#A3D7F0", "#68B4DE")   # player 2, #81C5E8, from a lighter top to a deeper foot
SAND = ("#F1CF95", "#D9A65A")  # player 1, #E6BB76
OUT = Path(__file__).resolve().parent.parent / "static" / "icons"


def vertical(size: tuple[int, int], top: str, bottom: str) -> Image.Image:
    width, height = size
    t, b = ImageColor.getrgb(top), ImageColor.getrgb(bottom)
    strip = Image.new("RGB", (1, height))
    for y in range(height):
        f = y / max(1, height - 1)
        strip.putpixel((0, y), tuple(round(t[i] + (b[i] - t[i]) * f) for i in range(3)))
    return strip.resize((width, height), Image.Resampling.NEAREST)


def capsule(image: Image.Image, box: tuple[float, float, float, float], colours: tuple[str, str]) -> None:
    x0, y0, x1, y1 = (round(v) for v in box)
    width, height = x1 - x0, y1 - y0
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, width - 1, height - 1], radius=width / 2, fill=255)
    image.paste(vertical((width, height), *colours), (x0, y0), mask)


def draw(size: int, inset: float) -> Image.Image:
    """`inset` is the margin around the mark as a fraction of the icon (larger for maskable)."""
    scale = 4  # draw big, downsample for clean edges
    s = size * scale
    image = vertical((s, s), BG_TOP, BG_BOTTOM)
    box = s * (1 - 2 * inset)
    bar, gap = box * 0.29, box * 0.13
    x1 = (s - 2 * bar - gap) / 2
    x2 = x1 + bar + gap
    foot = s * (1 - inset)
    capsule(image, (x1, foot - box * 0.56, x1 + bar, foot), SKY)  # the one behind
    capsule(image, (x2, foot - box, x2 + bar, foot), SAND)        # overtaking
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
