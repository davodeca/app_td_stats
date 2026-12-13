"""Draw the widget picker's pictures on Android 8 to 11 (android/.../drawable-nodpi/*_preview.png).

    venv\\Scripts\\python.exe scripts\\make_widget_preview.py [--fonts DIR]

One picture per widget: widget_preview.png (This week, 4 x 2), you_widget_preview.png (Your week,
2 x 2) and rival_widget_preview.png (You and your rival, 4 x 1). Android 12 and later draw the picker
preview from the matching layout/*_preview.xml instead. Each picture copies its layout: the same sample
strings (values/strings.xml, preview_*), the same colours (values/colors.xml) and the same sizes and
gaps as the widget's scores. Run it again after changing any of them; the output is committed.

--fonts names a folder holding Android's own Roboto-Regular.ttf (the variable one) and
DroidSansMono.ttf, for example copied from a phone with `adb pull /system/fonts/...`. Without it
the script falls back to Segoe UI and Consolas, which look close enough.
"""
from __future__ import annotations

import argparse
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
RES = ROOT / "android" / "app" / "src" / "main" / "res"
OUT = RES / "drawable-nodpi"

DP = 3                 # pixels per dp: the phone density the picture is drawn for (xxhdpi)
S = 2                  # drawn at twice the size, then scaled down for smooth edges

FALLBACKS = {
    "sans": ["C:/Windows/Fonts/segoeui.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
    "medium": ["C:/Windows/Fonts/seguisb.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "mono": ["C:/Windows/Fonts/consola.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"],
}


def resources(kind: str) -> dict[str, str]:
    tree = ET.parse(RES / "values" / f"{kind}s.xml")
    return {item.get("name"): (item.text or "") for item in tree.getroot().iter(kind)}


def font(kind: str, size_sp: float, folder: Path | None) -> ImageFont.FreeTypeFont:
    px = round(size_sp * DP * S)
    if folder is not None:
        android = folder / ("DroidSansMono.ttf" if kind == "mono" else "Roboto-Regular.ttf")
        if android.exists():
            face = ImageFont.truetype(str(android), px)
            if kind != "mono":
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
    """A widget-sized picture with the widget's rounded surface, and its fonts, strings and colours."""

    def __init__(self, w_dp: int, h_dp: int, folder: Path | None):
        self.w_dp, self.h_dp = w_dp, h_dp
        self.text, self.colour = resources("string"), resources("color")
        self.folder = folder
        self.image = Image.new("RGBA", (w_dp * DP * S, h_dp * DP * S), (0, 0, 0, 0))
        self.pen = ImageDraw.Draw(self.image)
        self.pen.rounded_rectangle((0, 0, self.image.width - 1, self.image.height - 1), radius=at(20),
                                   fill=self.colour["tb_surface"])

    def font(self, kind: str, size: float) -> ImageFont.FreeTypeFont:
        return font(kind, size, self.folder)

    def dot(self, x: float, y: float, colour: str) -> None:
        self.pen.ellipse((x, y - at(4), x + at(8), y + at(4)), fill=self.colour[colour])

    def done(self) -> Image.Image:
        return self.image.resize((self.w_dp * DP, self.h_dp * DP), Image.LANCZOS)


def draw(folder: Path | None) -> Image.Image:
    """This week, 4 x 2: layout/widget_preview.xml."""
    W_DP, H_DP = 300, 150
    c = Canvas(W_DP, H_DP, folder)
    text, colour, pen = c.text, c.colour, c.pen
    sans, medium, mono = (lambda size, kind=kind: c.font(kind, size) for kind in ("sans", "medium", "mono"))
    left, right = at(16), at(W_DP - 16)

    # The header row: the week, and the time left on the right. Centres follow the layout's line heights.
    pen.text((left, at(21.6)), text["preview_week"], font=medium(13), fill=colour["tb_text"], anchor="lm")
    pen.text((right, at(21.6)), text["preview_left"], font=sans(12), fill=colour["tb_text_dim"], anchor="rm")

    rows = [("preview_p1", "tb_p1", "preview_p1_return", "tb_pos", True),
            ("preview_p2", "tb_p2", "preview_p2_return", "tb_neg", False)]
    for n, (name, own, figure, tone, leading) in enumerate(rows):
        y = at(49.6 + 24.8 * n)
        pen.ellipse((left, y - at(4), left + at(8), y + at(4)), fill=colour[own])
        pen.text((left + at(16), y), text[name], font=medium(14), fill=colour[own], anchor="lm")
        pen.text((right, y), text[figure], font=mono(16), fill=colour[tone], anchor="rm")
        if leading:
            width = pen.textlength(text[figure], font=mono(16))
            pen.text((right - width - at(8), y), text["preview_leading"], font=sans(12), fill=colour["tb_text_dim"], anchor="rm")

    pen.text((left, at(H_DP - 14 - 7)), text["preview_status"], font=sans(12), fill=colour["tb_text_dim"], anchor="lm")
    return c.done()


def draw_you(folder: Path | None) -> Image.Image:
    """Your week, 2 x 2: layout/you_widget_preview.xml. The middle block sits between two equal gaps."""
    W_DP, H_DP = 150, 150
    c = Canvas(W_DP, H_DP, folder)
    text, colour, pen = c.text, c.colour, c.pen
    left = at(16)
    pen.text((left, at(14 + 7)), text["preview_week"], font=c.font("sans", 12), fill=colour["tb_text_dim"], anchor="lm")
    pen.text((left, at(H_DP - 14 - 7)), text["preview_left"], font=c.font("sans", 12), fill=colour["tb_text_dim"], anchor="lm")
    # Name (line 19dp), return (line 35dp), standing (line 16dp): 70dp, centred between the two small lines.
    top = (14 + 16 + (H_DP - 14 - 16 - 14 - 16) / 2) - 35
    c.dot(left, at(top + 9.5), "tb_p1")
    pen.text((left + at(14), at(top + 9.5)), text["preview_p1"], font=c.font("medium", 14), fill=colour["tb_p1"], anchor="lm")
    pen.text((left, at(top + 19 + 17.5)), text["preview_p1_return"], font=c.font("mono", 26), fill=colour["tb_pos"], anchor="lm")
    pen.text((left, at(top + 19 + 35 + 8)), text["preview_leading"], font=c.font("sans", 12), fill=colour["tb_text_dim"], anchor="lm")
    return c.done()


def draw_rival(folder: Path | None) -> Image.Image:
    """You and your rival, 4 x 1: layout/rival_widget_preview.xml."""
    W_DP, H_DP = 300, 64
    c = Canvas(W_DP, H_DP, folder)
    text, colour, pen = c.text, c.colour, c.pen
    y, x = at(H_DP / 2), at(16)
    for name, own, figure, tone in (("preview_p1", "tb_p1", "preview_p1_return", "tb_pos"),
                                    ("preview_p2", "tb_p2", "preview_p2_return", "tb_neg")):
        c.dot(x, y, own)
        x += at(14)
        pen.text((x, y), text[name], font=c.font("medium", 13), fill=colour[own], anchor="lm")
        x += pen.textlength(text[name], font=c.font("medium", 13)) + at(6)
        pen.text((x, y), text[figure], font=c.font("mono", 15), fill=colour[tone], anchor="lm")
        x += pen.textlength(text[figure], font=c.font("mono", 15)) + at(16)
    pen.text((at(W_DP - 16), y), text["preview_left"], font=c.font("sans", 12), fill=colour["tb_text_dim"], anchor="rm")
    return c.done()


PICTURES = {"widget_preview.png": draw, "you_widget_preview.png": draw_you, "rival_widget_preview.png": draw_rival}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fonts", type=Path, help="folder with Android's Roboto-Regular.ttf and DroidSansMono.ttf")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    for name, make in PICTURES.items():
        picture = make(args.fonts)
        picture.save(OUT / name, optimize=True)
        print(f"Wrote {(OUT / name).relative_to(ROOT)} ({picture.width} x {picture.height})")


if __name__ == "__main__":
    main()
