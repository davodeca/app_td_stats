"""Draw the widget picker's pictures on Android 8 to 11 (android/.../drawable-nodpi/*_preview.png).

    venv\\Scripts\\python.exe scripts\\make_widget_preview.py [--fonts DIR]

One picture per widget: widget_preview.png (This week, 4 x 2), you_widget_preview.png (Your week,
2 x 2) and rival_widget_preview.png (You and your rival, 4 x 1), each twice: on light glass in
drawable-nodpi and on dark glass in drawable-night-nodpi, as the widget's glass follows the phone's
dark mode when it cannot read the wallpaper (drawable/glass_phone). Android 12 and later draw the
picker preview from the matching layout/*_preview.xml instead. Each picture copies its layout: the
same sample strings (values/strings.xml, preview_*), the same colours (values(-night)/glass.xml), the
same glass (color/glass_*_fill.xml under drawable/glass_*_edges.xml, see-through where the plate is)
and the same sizes and gaps as the widget's scores. Run it again after changing any of them; the
output is committed.

--fonts names a folder holding Android's own Roboto-Regular.ttf (the variable one), for example
copied from a phone with `adb pull /system/fonts/Roboto-Regular.ttf`. Without it the script falls
back to Segoe UI, which looks close enough.
"""
from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "android" / "app" / "src" / "main" / "res"
ANDROID = "{http://schemas.android.com/apk/res/android}"

DP = 3                 # pixels per dp: the phone density the picture is drawn for (xxhdpi)
S = 2                  # drawn at twice the size, then scaled down for smooth edges

FALLBACKS = {
    "sans": ["C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
    "medium": ["C:/Windows/Fonts/seguisb.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
}

# The track and the part gone of the week's progress line: the text colour at these strengths
# (color/glass_track.xml, color/glass_elapsed.xml, Palette.track and Palette.elapsed).
TRACK, ELAPSED = 0.16, 0.62
GONE = 0.69            # 4d 19h of the week gone, the sample's "2d 05h left" (layout/widget_preview.xml)


def strings() -> dict[str, str]:
    tree = ET.parse(RES / "values" / "strings.xml")
    return {item.get("name"): (item.text or "") for item in tree.getroot().iter("string")}


def rgba(value: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
    """#RRGGBB or #AARRGGBB, times alpha."""
    v = value.lstrip("#")
    a, rgb = (int(v[:2], 16), v[2:]) if len(v) == 8 else (255, v)
    return int(rgb[0:2], 16), int(rgb[2:4], 16), int(rgb[4:6], 16), round(a * alpha)


def glass_colours(night: bool) -> dict[str, tuple[int, int, int, int]]:
    tree = ET.parse(RES / ("values-night" if night else "values") / "glass.xml")
    return {item.get("name"): rgba(item.text) for item in tree.getroot().iter("color")}


def fill(night: bool) -> tuple[int, int, int, int]:
    """The plate's colour and alpha (color/glass_*_fill.xml; Android 8 to 11 use these, not the -v31 tints)."""
    item = ET.parse(RES / "color" / f"glass_{'dark' if night else 'light'}_fill.xml").getroot().find("item")
    return rgba(item.get(f"{ANDROID}color"), float(item.get(f"{ANDROID}alpha")))


def edges(night: bool) -> list[dict]:
    """The light, depth and rims over the plate, in order (drawable/glass_*_edges.xml)."""
    root = ET.parse(RES / "drawable" / f"glass_{'dark' if night else 'light'}_edges.xml").getroot()
    layers = []
    for item in root.iter("item"):
        inset = float((item.get(f"{ANDROID}left") or "0dp").removesuffix("dp"))
        shape = item.find("shape")
        if (g := shape.find("gradient")) is not None:
            layers.append({"kind": "gradient", "angle": int(g.get(f"{ANDROID}angle")),
                           "colour": rgba(g.get(f"{ANDROID}startColor")), "until": float(g.get(f"{ANDROID}centerY"))})
        if (s := shape.find("stroke")) is not None:
            layers.append({"kind": "stroke", "inset": inset, "colour": rgba(s.get(f"{ANDROID}color")),
                           "width": float(s.get(f"{ANDROID}width").removesuffix("dp"))})
    return layers


def font(kind: str, size_sp: float, folder: Path | None) -> ImageFont.FreeTypeFont:
    px = round(size_sp * DP * S)
    if folder is not None:
        android = folder / "Roboto-Regular.ttf"
        if android.exists():
            face = ImageFont.truetype(str(android), px)
            weight = 500 if kind == "medium" else 400  # sans-serif-medium is Roboto at 500
            axes = face.get_variation_axes()  # the variable Roboto: set its weight, keep the rest
            names = [a["name"].decode() if isinstance(a["name"], bytes) else a["name"] for a in axes]
            face.set_variation_by_axes([weight if n == "Weight" else a["default"] for n, a in zip(names, axes)])
            return face
    for candidate in FALLBACKS[kind]:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, px)
    raise SystemExit(f"No {kind} font found: pass --fonts")


def at(dp: float) -> float:
    return dp * DP * S


class Canvas:
    """A widget-sized picture with the widget's glass plate, and its fonts, strings and colours."""

    def __init__(self, w_dp: int, h_dp: int, folder: Path | None, night: bool):
        self.w_dp, self.h_dp = w_dp, h_dp
        self.text, self.colour = strings(), glass_colours(night)
        self.folder = folder
        self.image = Image.new("RGBA", (w_dp * DP * S, h_dp * DP * S), (0, 0, 0, 0))
        self.plate(night)
        self.pen = ImageDraw.Draw(self.image)

    def plate(self, night: bool) -> None:
        w, h = self.image.size
        box, radius = (0, 0, w - 1, h - 1), at(20)
        shape = Image.new("L", (w, h), 0)
        ImageDraw.Draw(shape).rounded_rectangle(box, radius=radius, fill=255)
        self.image.paste(Image.new("RGBA", (w, h), fill(night)), mask=shape)
        for layer in edges(night):
            over = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            pen = ImageDraw.Draw(over)
            if layer["kind"] == "gradient":
                r, g, b, a = layer["colour"]
                for y in range(h):
                    t = y / (h - 1) if layer["angle"] == 270 else 1 - y / (h - 1)  # 270: from the top
                    strength = max(0.0, 1 - t / layer["until"])
                    pen.line([(0, y), (w, y)], fill=(r, g, b, round(a * strength)))
                clipped = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                clipped.paste(over, mask=shape)
                over = clipped
            else:
                i = at(layer["inset"])
                pen.rounded_rectangle((i, i, w - 1 - i, h - 1 - i), radius=radius - i,
                                      outline=layer["colour"], width=round(at(layer["width"])))
            self.image = Image.alpha_composite(self.image, over)

    def font(self, kind: str, size: float) -> ImageFont.FreeTypeFont:
        return font(kind, size, self.folder)

    def faded(self, name: str, strength: float) -> tuple[int, int, int, int]:
        r, g, b, a = self.colour[name]
        return r, g, b, round(a * strength)

    def dot(self, x: float, y: float, colour: str) -> None:
        self.pen.ellipse((x, y - at(4), x + at(8), y + at(4)), fill=self.colour[colour])

    def done(self) -> Image.Image:
        return self.image.resize((self.w_dp * DP, self.h_dp * DP), Image.LANCZOS)


def draw(folder: Path | None, night: bool) -> Image.Image:
    """This week, 4 x 2: layout/widget_preview.xml."""
    W_DP, H_DP = 300, 150
    c = Canvas(W_DP, H_DP, folder, night)
    text, colour, pen = c.text, c.colour, c.pen
    sans, medium = (lambda size, kind=kind: c.font(kind, size) for kind in ("sans", "medium"))
    left, right = at(16), at(W_DP - 16)

    # The header row: the week, and the time left on the right. Centres follow the layout's line heights.
    pen.text((left, at(21.6)), text["preview_week"], font=medium(13), fill=colour["glass_ink"], anchor="lm")
    pen.text((right, at(21.6)), text["preview_left"], font=sans(12), fill=colour["glass_dim"], anchor="rm")
    # The week's progress: 6dp under the 15.2dp header line, 3dp high, then 4dp to the rows.
    bar = at(14 + 15.2 + 6)
    pen.rounded_rectangle((left, bar, right, bar + at(3)), radius=at(1.5), fill=c.faded("glass_ink", TRACK))
    pen.rounded_rectangle((left, bar, left + (right - left) * GONE, bar + at(3)), radius=at(1.5),
                          fill=c.faded("glass_ink", ELAPSED))

    # Rows of 3dp + a 19.9dp line (the 17sp figure) + 3dp, from 4dp under the bar.
    rows = [("preview_p1", "glass_p1", "preview_p1_return", "glass_pos", True),
            ("preview_p2", "glass_p2", "preview_p2_return", "glass_neg", False)]
    for n, (name, own, figure, tone, leading) in enumerate(rows):
        y = at(14 + 15.2 + 6 + 3 + 4 + 12.95 + 25.9 * n)
        pen.ellipse((left, y - at(4), left + at(8), y + at(4)), fill=colour[own])
        pen.text((left + at(16), y), text[name], font=medium(14), fill=colour[own], anchor="lm")
        pen.text((right, y), text[figure], font=medium(17), fill=colour[tone], anchor="rm")
        if leading:
            width = pen.textlength(text[figure], font=medium(17))
            pen.text((right - width - at(8), y), text["preview_leading"], font=sans(12), fill=colour["glass_dim"], anchor="rm")

    pen.text((left, at(H_DP - 14 - 7)), text["preview_status"], font=sans(12), fill=colour["glass_dim"], anchor="lm")
    return c.done()


def draw_you(folder: Path | None, night: bool) -> Image.Image:
    """Your week, 2 x 2: layout/you_widget_preview.xml. The middle block sits between two equal gaps."""
    W_DP, H_DP = 150, 150
    c = Canvas(W_DP, H_DP, folder, night)
    text, colour, pen = c.text, c.colour, c.pen
    left = at(16)
    pen.text((left, at(14 + 7)), text["preview_week"], font=c.font("sans", 12), fill=colour["glass_dim"], anchor="lm")
    pen.text((left, at(H_DP - 14 - 7)), text["preview_left"], font=c.font("sans", 12), fill=colour["glass_dim"], anchor="lm")
    # Name (line 19dp), return (line 35dp), standing (line 16dp): 70dp, centred between the two small lines.
    top = (14 + 16 + (H_DP - 14 - 16 - 14 - 16) / 2) - 35
    c.dot(left, at(top + 9.5), "glass_p1")
    pen.text((left + at(14), at(top + 9.5)), text["preview_p1"], font=c.font("medium", 14), fill=colour["glass_p1"], anchor="lm")
    pen.text((left, at(top + 19 + 17.5)), text["preview_p1_return"], font=c.font("medium", 30), fill=colour["glass_pos"], anchor="lm")
    pen.text((left, at(top + 19 + 35 + 8)), text["preview_leading"], font=c.font("sans", 12), fill=colour["glass_dim"], anchor="lm")
    return c.done()


def draw_rival(folder: Path | None, night: bool) -> Image.Image:
    """You and your rival, 4 x 1: layout/rival_widget_preview.xml. Two players, 12dp apart; no time left."""
    W_DP, H_DP = 300, 64
    c = Canvas(W_DP, H_DP, folder, night)
    text, colour, pen = c.text, c.colour, c.pen
    y, x = at(H_DP / 2), at(16)
    for name, own, figure, tone in (("preview_p1", "glass_p1", "preview_p1_return", "glass_pos"),
                                    ("preview_p2", "glass_p2", "preview_p2_return", "glass_neg")):
        c.dot(x, y, own)
        x += at(14)
        pen.text((x, y), text[name], font=c.font("medium", 13), fill=colour[own], anchor="lm")
        x += pen.textlength(text[name], font=c.font("medium", 13)) + at(6)
        pen.text((x, y), text[figure], font=c.font("medium", 15), fill=colour[tone], anchor="lm")
        x += pen.textlength(text[figure], font=c.font("medium", 15)) + at(12)
    return c.done()


PICTURES = {"widget_preview.png": draw, "you_widget_preview.png": draw_you, "rival_widget_preview.png": draw_rival}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fonts", type=Path, help="folder with Android's Roboto-Regular.ttf")
    args = parser.parse_args()
    for night, folder in ((False, "drawable-nodpi"), (True, "drawable-night-nodpi")):
        out = RES / folder
        out.mkdir(parents=True, exist_ok=True)
        for name, make in PICTURES.items():
            picture = make(args.fonts, night)
            picture.save(out / name, optimize=True)
            print(f"Wrote {(out / name).relative_to(ROOT)} ({picture.width} x {picture.height})")


if __name__ == "__main__":
    main()
