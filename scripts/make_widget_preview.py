"""Draw android/.../drawable-nodpi/widget_preview.png, the widget picker's picture on Android 8 to 11.

    venv\\Scripts\\python.exe scripts\\make_widget_preview.py [--fonts DIR]

Android 12 and later draw the picker preview from layout/widget_preview.xml instead. This picture
copies that layout: the same sample strings (values/strings.xml, preview_*), the same colours
(values/colors.xml) and the same sizes and gaps as TradeBattleWidget's scores. Run it again after
changing either file; the output is committed.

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
OUT = RES / "drawable-nodpi" / "widget_preview.png"

W_DP, H_DP = 300, 150  # a 4 x 2 widget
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


def draw(folder: Path | None) -> Image.Image:
    text, colour = resources("string"), resources("color")
    sans, medium, mono = (lambda size, kind=kind: font(kind, size, folder) for kind in ("sans", "medium", "mono"))

    def at(dp: float) -> float:
        return dp * DP * S

    image = Image.new("RGBA", (W_DP * DP * S, H_DP * DP * S), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle((0, 0, image.width - 1, image.height - 1), radius=at(20), fill=colour["tb_surface"])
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
    return image.resize((W_DP * DP, H_DP * DP), Image.LANCZOS)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fonts", type=Path, help="folder with Android's Roboto-Regular.ttf and DroidSansMono.ttf")
    args = parser.parse_args()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    draw(args.fonts).save(OUT, optimize=True)
    print(f"Wrote {OUT.relative_to(ROOT)} ({W_DP * DP} x {H_DP * DP})")


if __name__ == "__main__":
    main()
