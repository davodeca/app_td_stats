"""Draw the app icons into static/icons/. Run once; the PNGs are committed.

The mark is the scoreboard itself: two players' bars, rising, in their colours (sky, then
sand overtaking) on the app's Graphite, lit softly from above. Capsule bars with a gentle
tone from top to bottom; no baseline, no outline. Colours follow the tokens in
static/app.css. The Android app's launcher icon (android/) draws the same mark.

Besides Graphite, three styles a person can pick under Appearance, as the Home Screen icon of
an iPhone (the apple-touch-icon follows the choice): Glass (a deep blue-grey with bars that
look like lit glass), Light and Mono. Each is written as icon-180-<style>.png.

The Android app (android/) has the same four as launcher icons a person can switch between:
for each style the bars alone on a transparent square (its adaptive icon's foreground, sized
to the launcher's safe zone) and the background as a gradient drawable. The monochrome layer
for Android 13's themed icons is a vector with the same geometry (ic_launcher_mono.xml).

    venv\\Scripts\\python.exe scripts\\make_icons.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageChops, ImageColor, ImageDraw

BG_TOP, BG_BOTTOM = "#2C2C31", "#0F0F12"  # Graphite, a little lighter at the top
SKY = ("#A3D7F0", "#68B4DE")   # player 2, #81C5E8, from a lighter top to a deeper foot
SAND = ("#F1CF95", "#D9A65A")  # player 1, #E6BB76
OUT = Path(__file__).resolve().parent.parent / "static" / "icons"
ANDROID_RES = Path(__file__).resolve().parent.parent / "android" / "app" / "src" / "main" / "res"
ANDROID_INSET = 0.30  # of the 108dp layer: the mark then fills the 72dp icon as it fills the web one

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


def draw(size: int, inset: float, style: str = "graphite", background: bool = True) -> Image.Image:
    """`inset` is the margin around the mark as a fraction of the icon (larger for maskable).
    Without the background the bars stand on a transparent square (an Android foreground)."""
    top, bottom, behind, ahead, glass = STYLES[style]
    scale = 4  # draw big, downsample for clean edges
    s = size * scale
    image = vertical((s, s), top, bottom) if background else Image.new("RGBA", (s, s), (0, 0, 0, 0))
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
    badge(96).save(OUT / "badge-96.png")
    if ANDROID_RES.is_dir():
        android()


def badge(size: int) -> Image.Image:
    """The small icon in Android's status bar beside an alert: the mark in white on nothing
    (Android draws it in its own colour from the alpha), the bar behind fainter."""
    scale = 4
    s = size * scale
    image = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    inset = 0.10
    box = s * (1 - 2 * inset)
    bar, gap = box * 0.29, box * 0.13
    x1 = (s - 2 * bar - gap) / 2
    x2 = x1 + bar + gap
    foot = s * (1 - inset)
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle([x1, foot - box * 0.56, x1 + bar, foot], radius=bar / 2, fill=(255, 255, 255, 150))
    pen.rounded_rectangle([x2, foot - box, x2 + bar, foot], radius=bar / 2, fill=(255, 255, 255, 255))
    return image.resize((size, size), Image.Resampling.LANCZOS)


def capsule_path(x: float, top: float, width: float, bottom: float) -> str:
    r = width / 2
    return (f"M{x:.3f},{top + r:.3f} A{r:.3f},{r:.3f} 0 0 1 {x + width:.3f},{top + r:.3f} "
            f"L{x + width:.3f},{bottom - r:.3f} A{r:.3f},{r:.3f} 0 0 1 {x:.3f},{bottom - r:.3f} Z")


def android() -> None:
    """The launcher icons of android/: a foreground and a background per style, one monochrome."""
    nodpi, drawable = ANDROID_RES / "drawable-nodpi", ANDROID_RES / "drawable"
    for style, (top, bottom, *_rest) in STYLES.items():
        draw(432, ANDROID_INSET, style, background=False).save(nodpi / f"ic_fg_{style}.png")
        (drawable / f"ic_bg_{style}.xml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            f"<!-- Drawn by scripts/make_icons.py: the {style} icon's background, lighter at the top. -->\n"
            '<shape xmlns:android="http://schemas.android.com/apk/res/android" android:shape="rectangle">\n'
            f'    <gradient android:angle="270" android:startColor="{top}" android:endColor="{bottom}" />\n'
            "</shape>\n", encoding="utf-8", newline="\n")
    # The monochrome layer: the launcher fills it with the phone's own colour; the bar behind is fainter.
    box = 108 * (1 - 2 * ANDROID_INSET)
    bar, gap = box * 0.29, box * 0.13
    x1 = (108 - 2 * bar - gap) / 2
    x2 = x1 + bar + gap
    foot = 108 * (1 - ANDROID_INSET)
    (drawable / "ic_launcher_mono.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!-- Drawn by scripts/make_icons.py: the mark for Android 13's themed icons. -->\n"
        '<vector xmlns:android="http://schemas.android.com/apk/res/android"\n'
        '    android:width="108dp" android:height="108dp" android:viewportWidth="108" android:viewportHeight="108">\n'
        f'    <path android:fillColor="#FFFFFF" android:fillAlpha="0.55" android:pathData="{capsule_path(x1, foot - box * 0.56, bar, foot)}" />\n'
        f'    <path android:fillColor="#FFFFFF" android:pathData="{capsule_path(x2, foot - box, bar, foot)}" />\n'
        "</vector>\n", encoding="utf-8", newline="\n")
    # The status-bar icon beside an alert (the app's DelegationService): the same mark, filling 24dp.
    box, inset = 24 * 0.80, 24 * 0.10
    bar, gap = box * 0.29, box * 0.13
    x1 = (24 - 2 * bar - gap) / 2
    x2 = x1 + bar + gap
    foot = 24 - inset
    (drawable / "ic_notification.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!-- Drawn by scripts/make_icons.py: the small icon beside an alert in the status bar. -->\n"
        '<vector xmlns:android="http://schemas.android.com/apk/res/android"\n'
        '    android:width="24dp" android:height="24dp" android:viewportWidth="24" android:viewportHeight="24">\n'
        f'    <path android:fillColor="#FFFFFF" android:fillAlpha="0.6" android:pathData="{capsule_path(x1, foot - box * 0.56, bar, foot)}" />\n'
        f'    <path android:fillColor="#FFFFFF" android:pathData="{capsule_path(x2, foot - box, bar, foot)}" />\n'
        "</vector>\n", encoding="utf-8", newline="\n")
    print("wrote", ", ".join(sorted(p.name for p in OUT.iterdir())))


if __name__ == "__main__":
    main()
