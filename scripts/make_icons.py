"""Draw the app icons into static/icons/. Run once; the PNGs are committed.

The mark is the scoreboard itself: two players' bars, rising, in their colours (sky, then
sand overtaking) on the app's Graphite, lit softly from above. Capsule bars with a gentle
tone from top to bottom; no baseline, no outline. Colours follow the tokens in
static/app.css. The Android app's launcher icon (android/) draws the same mark.

Besides Graphite, three styles a person can pick under Appearance, as the Home Screen icon of
an iPhone (the apple-touch-icon follows the choice): Glass (a deep blue-grey with bars that
look like lit glass), Light and Mono. Each is written as icon-180-<style>.png.

    venv\\Scripts\\python.exe scripts\\make_icons.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageColor, ImageDraw

BG_TOP, BG_BOTTOM = "#2C2C31", "#0F0F12"  # Graphite, a little lighter at the top
SKY = ("#A3D7F0", "#68B4DE")   # player 2, #81C5E8, from a lighter top to a deeper foot
SAND = ("#F1CF95", "#D9A65A")  # player 1, #E6BB76
OUT = Path(__file__).resolve().parent.parent / "static" / "icons"

# Background top and bottom, the bar behind, the bar overtaking, and whether the bars are glass.
STYLES = {
    "graphite": (BG_TOP, BG_BOTTOM, SKY, SAND, False),
    "glass": ("#2A3650", "#0A0E17", ("#B5E1F6", "#5FA9D6"), ("#F6DBA8", "#D7A052"), True),
    "light": ("#FFFFFF", "#E6E6EB", ("#4596C4", "#1D6A93"), ("#C99543", "#8A5D14"), False),
    "mono": ("#2C2C2E", "#000000", ("#98989F", "#5E5E63"), ("#FFFFFF", "#D1D1D6"), False),
}


def vertical(size: tuple[int, int], top: str, bottom: str) -> Image.Image:
    width, height = size
    t, b = ImageColor.getrgb(top), ImageColor.getrgb(bottom)
    strip = Image.new("RGB", (1, height))
    for y in range(height):
        f = y / max(1, height - 1)
        strip.putpixel((0, y), tuple(round(t[i] + (b[i] - t[i]) * f) for i in range(3)))
    return strip.resize((width, height), Image.Resampling.NEAREST)


def capsule(image: Image.Image, box: tuple[float, float, float, float], colours: tuple[str, str],
            glass: bool = False) -> None:
    x0, y0, x1, y1 = (round(v) for v in box)
    width, height = x1 - x0, y1 - y0
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, width - 1, height - 1], radius=width / 2, fill=255)
    if not glass:
        image.paste(vertical((width, height), *colours), (x0, y0), mask)
        return
    # Glass: the colour a little see-through, a soft sheen down the top of the bar, a bright rim.
    body = vertical((width, height), *colours).convert("RGBA")
    body.putalpha(mask.point(lambda v: v * 235 // 255))
    image.paste(body, (x0, y0), body)
    sheen = Image.new("L", (width, height), 0)
    reach = round(height * 0.55)
    for y in range(reach):
        ImageDraw.Draw(sheen).line([(0, y), (width, y)], fill=round(105 * (1 - y / reach) ** 1.6))
    inner = Image.new("L", (width, height), 0)
    edge = max(2, round(width * 0.07))
    ImageDraw.Draw(inner).rounded_rectangle([edge, edge, width - 1 - edge, height - 1 - edge],
                                            radius=(width - 2 * edge) / 2, fill=255)
    sheen = ImageChops.multiply(sheen, inner)
    image.paste(Image.new("RGB", (width, height), "#FFFFFF"), (x0, y0), sheen)
    rim = Image.new("L", (width, height), 0)
    ImageDraw.Draw(rim).rounded_rectangle([0, 0, width - 1, height - 1], radius=width / 2,
                                          outline=95, width=max(2, round(width * 0.035)))
    image.paste(Image.new("RGB", (width, height), "#FFFFFF"), (x0, y0), rim)


def draw(size: int, inset: float, style: str = "graphite") -> Image.Image:
    """`inset` is the margin around the mark as a fraction of the icon (larger for maskable)."""
    top, bottom, behind, ahead, glass = STYLES[style]
    scale = 4  # draw big, downsample for clean edges
    s = size * scale
    image = vertical((s, s), top, bottom)
    box = s * (1 - 2 * inset)
    bar, gap = box * 0.29, box * 0.13
    x1 = (s - 2 * bar - gap) / 2
    x2 = x1 + bar + gap
    foot = s * (1 - inset)
    capsule(image, (x1, foot - box * 0.56, x1 + bar, foot), behind, glass)  # the one behind
    capsule(image, (x2, foot - box, x2 + bar, foot), ahead, glass)          # overtaking
    return image.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    draw(180, 0.20).save(OUT / "icon-180.png")
    draw(192, 0.20).save(OUT / "icon-192.png")
    draw(512, 0.20).save(OUT / "icon-512.png")
    draw(512, 0.28).save(OUT / "icon-512-maskable.png")
    draw(32, 0.14).save(OUT / "favicon-32.png")
    draw(64, 0.14).save(OUT / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    for style in STYLES:
        if style != "graphite":
            draw(180, 0.20, style).save(OUT / f"icon-180-{style}.png")
    print("wrote", ", ".join(sorted(p.name for p in OUT.iterdir())))


if __name__ == "__main__":
    main()
