"""Checks that hold the frontend to the art direction: tokens, contrast, formatting, PWA."""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image

from app import icons, main, present

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "app.css").read_text(encoding="utf-8")
TEMPLATES = sorted((ROOT / "templates").glob("*.html"))

# The palette (2026-12-13, the Apple-style redesign the players asked for; nine accents and the
# Glass style 2026-12-20): Graphite greys in even steps, green for gains, a soft red for losses,
# sand and sky for the first two players (peach and pistachio for a third and fourth), and one
# accent for what can be pressed, Ocean unless the person picks another in Appearance. The
# swatches show every choice on the Appearance page at once.
# PROMPT.md's original art direction had zinc and no accent; the code wins.
SPEC_TOKENS = {
    "--bg": "#0B0B0D", "--surface": "#1C1C1E", "--surface-2": "#232325", "--surface-3": "#2C2C2E",
    "--raised": "#48484A", "--shadow": "#000000", "--border": "#2C2C2E", "--border-strong": "#3A3A3C",
    "--text": "#F5F5F7", "--text-dim": "#98989F", "--text-faint": "#48484A",
    "--pos": "#30D158", "--pos-soft": "#0E2A17", "--neg": "#FF6961", "--neg-soft": "#3A1716",
    "--p1": "#E6BB76", "--p2": "#81C5E8", "--p3": "#EFA683", "--p4": "#C4D68C",
    "--a-fill": "#0066CC", "--a-press": "#0058B0", "--a-hi": "#409CFF", "--a-lo": "#0058B0",
    "--a-tint-d": "#0C2540", "--a-tint-l": "#E3EEFC", "--on-accent": "#FFFFFF",
    "--sw-graphite": "#0B0B0D", "--sw-black": "#000000", "--sw-light": "#F2F2F7",
    "--sw-card-dark": "#1C1C1E", "--sw-card-light": "#FFFFFF", "--sw-line-light": "#D1D1D6", "--sw-mono": "#636366",
    "--sw-pos": "#30D158", "--sw-neg": "#FF6961", "--sw-pos-light": "#187232", "--sw-neg-light": "#C42B2B",
    "--sw-indigo": "#4B4FC4", "--sw-crimson": "#BE2945", "--sw-olive": "#5C6B0E",
    "--sw-blue": "#0066CC", "--sw-violet": "#7559D1", "--sw-green": "#1E7B3C", "--sw-teal": "#0F766E",
    "--sw-sky": "#0369A1", "--sw-amber": "#9A5A00", "--sw-orange": "#C0392B", "--sw-pink": "#C8255E",
    "--sw-larp": "#06080B", "--sw-larp-card": "#0C1116", "--sw-larp-edge": "#2A3540", "--sw-larp-grid": "#161D25",
    "--sw-larp-amber": "#FFB547", "--sw-larp-cyan": "#4FC8DD", "--sw-larp-light": "#EEF1F4",
    "--sw-larp-edge-light": "#C3CBD3", "--sw-larp-grid-light": "#E2E7EC",
    "--sw-glass": "#0B0B0D", "--sw-glass-card": "#26262A", "--sw-glass-edge": "#3C3C42",
    "--sw-glass-glow": "#3A3022", "--sw-glass-glow-2": "#1F323D", "--sw-glass-light": "#ECEEF2",
    "--sw-glass-edge-light": "#D3D6DD", "--sw-glass-glow-light": "#EBDCC1", "--sw-glass-glow-light-2": "#C6DEEC",
}

# Pure black: the same, on a true black page (an OLED screen leaves it unlit).
BLACK_TOKENS = {"--bg": "#000000", "--text": "#FFFFFF"}

# Light, chosen in Appearance or Match phone on a light phone. Same rules: grey neutrals, 4.5:1
# text, the players' colours taken darker so a name reads on white.
LIGHT_TOKENS = {
    "--bg": "#F2F2F7", "--surface": "#FFFFFF", "--surface-2": "#F7F7FA", "--surface-3": "#EDEDF2",
    "--raised": "#FFFFFF", "--shadow": "#C7C7CC", "--border": "#E5E5EA", "--border-strong": "#D1D1D6",
    "--text": "#1C1C1E", "--text-dim": "#5E5E63", "--text-faint": "#C7C7CC",
    "--pos": "#187232", "--pos-soft": "#E4F4E8", "--neg": "#C42B2B", "--neg-soft": "#FCEAEA",
    "--p1": "#8A5D14", "--p2": "#1D6A93", "--p3": "#A44D27", "--p4": "#526C16",
}

# The accent colours a person can pick, as on an iPhone (Blue is the root block's own).
ACCENT_TOKENS = {
    "violet": ("#7559D1", "#664ABF", "#C1B5F7", "#5A3EBF", "#252038", "#ECE7FB"),
    "green": ("#1E7B3C", "#196832", "#63D483", "#196832", "#0F2A1A", "#E2F3E7"),
    "teal": ("#0F766E", "#0B635C", "#5EE0CB", "#0B635C", "#0C2927", "#DDF3EF"),
    "sky": ("#0369A1", "#03598A", "#7CCBF5", "#03598A", "#0B2333", "#E0F0FA"),
    "amber": ("#9A5A00", "#844C00", "#F7C25E", "#7E4A00", "#30230A", "#FBEFD8"),
    "orange": ("#C0392B", "#A83224", "#FF9E8A", "#A83224", "#3A1712", "#FCE7E2"),
    "pink": ("#C8255E", "#AE1F51", "#FF8DB3", "#AE1F51", "#3A1525", "#FBE6EE"),
    "indigo": ("#4B4FC4", "#3E41AC", "#B3B8FF", "#3E41AC", "#1C1E3D", "#E8E9FB"),
    "crimson": ("#BE2945", "#A21E38", "#FF96A6", "#A21E38", "#35131B", "#FAE5E8"),
    "olive": ("#5C6B0E", "#4D5A0A", "#CFDD6E", "#4D5A0A", "#23280C", "#EFF3D8"),
    "graphite": ("#636366", "#545458", "#C7C7CC", "#545458", "#333336", "#E8E8ED"),
}
# The tinted themes, for Clean and Glass: what they change on top of dark or light.
TINT_TOKENS = {
    "midnight": {"--bg": "#0A1020", "--surface": "#141C31", "--surface-2": "#1A233B", "--surface-3": "#232D49", "--raised": "#3F4B70", "--cover": "#161F36",
                 "--border": "#243050", "--border-strong": "#34426A", "--text": "#EEF2FB", "--text-dim": "#ABB6D2", "--text-faint": "#3F4B70",
                 "--neg": "#FF8F87", "--lit-none": "#7C93D6"},
    "espresso": {"--bg": "#15100D", "--surface": "#221B17", "--surface-2": "#2A221D", "--surface-3": "#342A24", "--raised": "#57483E", "--cover": "#251E19",
                 "--border": "#33291F", "--border-strong": "#4A3C31", "--text": "#F7F1EA", "--text-dim": "#BBAD9E", "--text-faint": "#57483E",
                 "--neg": "#FF8F87", "--lit-none": "#C9A27C"},
    "sand": {"--bg": "#F5EEE2", "--surface": "#FCF8F0", "--surface-2": "#F6F0E4", "--surface-3": "#EAE1D0", "--raised": "#FFFDF8", "--cover": "#FFFCF6",
             "--border": "#E2D8C5", "--border-strong": "#CDBFA6", "--text": "#221C12", "--text-dim": "#574C3B", "--text-faint": "#CDBFA6",
             "--pos": "#0F5E26", "--neg": "#A81E1E", "--lit-none": "#E3CFA4", "--p1": "#704608", "--p2": "#13557A", "--p3": "#863A1B", "--p4": "#42570F"},
}
# LARP, the trading-terminal style (app.css section 9): blue-black greys, a faint grid, cyan for
# neutral information and amber for warnings. The players keep their own colours (Clean's), so a
# player looks the same in every style; the light mode takes them a little darker for its white.
LARP_TOKENS = {
    "--bg": "#06080B", "--surface": "#0C1116", "--surface-2": "#10161C", "--surface-3": "#161D25",
    "--raised": "#26303B", "--border": "#1B232C", "--border-strong": "#2A3540",
    "--text": "#E6EDF3", "--text-dim": "#8E9BA9", "--text-faint": "#2E3A46",
    "--pos": "#2EE6A0", "--pos-soft": "#082519", "--neg": "#FF6B80", "--neg-soft": "#2C0C14",
    "--info": "#4FC8DD", "--warn": "#FFB547", "--warn-soft": "#2A1E08", "--grid": "#0D1218",
}
LARP_BLACK_TOKENS = {"--bg": "#000000", "--grid": "#0D1218"}
LARP_LIGHT_TOKENS = {
    "--bg": "#EEF1F4", "--surface": "#FFFFFF", "--surface-2": "#F6F8FA", "--surface-3": "#E8ECF0",
    "--raised": "#FFFFFF", "--border": "#D8DEE4", "--border-strong": "#C3CBD3",
    "--text": "#0D1319", "--text-dim": "#4F5B67", "--text-faint": "#B9C2CB",
    "--pos": "#08703F", "--pos-soft": "#E2F5EC", "--neg": "#BE1E3D", "--neg-soft": "#FCE8EC",
    "--p1": "#7F5510", "--p2": "#1A6188", "--p3": "#984522", "--p4": "#4A6214",
    "--info": "#006F85", "--warn": "#8A5300", "--warn-soft": "#FBEFD9", "--grid": "#E2E7EC",
}
# LARP's other terminals (Appearance): whose page, words and headings; gains, losses and the players
# keep LARP's own colours in all of them.
TERM_TOKENS = {
    "amber": {"--bg": "#0B0804", "--surface": "#130E07", "--surface-2": "#19130A", "--surface-3": "#21190F", "--raised": "#37291A", "--border": "#281E12",
            "--border-strong": "#40301D", "--text": "#FBE3BC", "--text-dim": "#B79B70", "--text-faint": "#453420", "--info": "#FFB454", "--warn": "#FF9466",
            "--warn-soft": "#331A0E", "--grid": "#150F08"},
    "green": {"--bg": "#040A07", "--surface": "#09120D", "--surface-2": "#0D1812", "--surface-3": "#122018", "--raised": "#22382B", "--border": "#15251B",
            "--border-strong": "#22392B", "--text": "#D3F5DF", "--text-dim": "#7FAA90", "--text-faint": "#243C2E", "--info": "#7FE3A8", "--warn": "#F0C55A",
            "--warn-soft": "#2A220A", "--grid": "#09130D"},
    "navy": {"--bg": "#050A18", "--surface": "#0A1124", "--surface-2": "#0E172E", "--surface-3": "#14203D", "--raised": "#26375E", "--border": "#172443",
            "--border-strong": "#273A62", "--text": "#E6EDFB", "--text-dim": "#94A5C8", "--text-faint": "#2B3D66", "--info": "#83B6FF", "--warn": "#FFC061",
            "--warn-soft": "#2B200C", "--grid": "#0A1226"},
}
TERM_LIGHT_TOKENS = {
    "amber": {"--bg": "#F4EDE0", "--surface": "#FFFBF2", "--surface-2": "#FAF3E6", "--surface-3": "#EEE4D2", "--raised": "#FFFFFF", "--border": "#E2D6BF",
            "--border-strong": "#CDBD9F", "--text": "#23190B", "--text-dim": "#655439", "--text-faint": "#CDBD9F", "--info": "#7E4B00", "--warn": "#9A3412",
            "--warn-soft": "#FBE6DB", "--grid": "#E9DFCC"},
    "green": {"--bg": "#ECF3EE", "--surface": "#FBFEFC", "--surface-2": "#F3F9F5", "--surface-3": "#E2ECE5", "--raised": "#FFFFFF", "--border": "#D1DED5",
            "--border-strong": "#B7C9BD", "--text": "#0B1911", "--text-dim": "#475C4F", "--text-faint": "#B7C9BD", "--info": "#0A6540", "--warn": "#7A5600",
            "--warn-soft": "#F6EFD5", "--grid": "#DDE8E0"},
    "navy": {"--bg": "#EBF0F9", "--surface": "#FFFFFF", "--surface-2": "#F4F7FC", "--surface-3": "#E3EAF6", "--raised": "#FFFFFF", "--border": "#D2DBEB",
            "--border-strong": "#B9C6DE", "--text": "#0A142E", "--text-dim": "#485777", "--text-faint": "#B9C6DE", "--info": "#1B51AB", "--warn": "#8A5300",
            "--warn-soft": "#FBEFD9", "--grid": "#DDE5F2"},
}
# Glass (app.css section 9), the default (2026-12-29): neutral greys, and the still light behind the
# page in the two rivals' own colours (--lit-*, the bright shades in every mode). These solid
# colours are what it falls back to; the see-through ones are mixed from them, and
# test_text_stays_readable_on_the_glass_itself checks what that comes to on the screen.
GLASS_TOKENS = {
    "--bg": "#0B0B0D", "--surface": "#1B1B1E", "--surface-2": "#232327", "--surface-3": "#2D2D32",
    "--raised": "#4A4A51", "--cover": "#1D1D20", "--border": "#29292D", "--border-strong": "#3C3C42",
    "--text": "#F5F5F7", "--text-dim": "#A9A9B1", "--text-faint": "#4A4A51", "--neg": "#FF8880",
    "--lit-p1": "#E6BB76", "--lit-p2": "#81C5E8", "--lit-p3": "#EFA683", "--lit-p4": "#C4D68C", "--lit-none": "#8E98B8",
}
GLASS_BLACK_TOKENS = {"--bg": "#000000", "--text": "#FFFFFF"}
GLASS_LIGHT_TOKENS = {
    "--bg": "#ECEEF2", "--surface": "#FAFBFC", "--surface-2": "#F1F2F5", "--surface-3": "#E4E6EA",
    "--raised": "#FFFFFF", "--cover": "#FFFFFF", "--border": "#DFE1E6", "--border-strong": "#C8CBD2",
    "--text": "#15161A", "--text-dim": "#50535B", "--text-faint": "#BFC3CB",
    "--pos": "#0F5E26", "--neg": "#A81E1E", "--lit-none": "#C3CDE6",
    "--p1": "#704608", "--p2": "#13557A", "--p3": "#863A1B", "--p4": "#42570F",
}
GLASS_OCEAN = "#6BB3FF"  # the one accent whose words are lighter on glass than elsewhere
STYLES = ("glass", "clean", "larp")
ACCENT_PARTS = ("--a-fill", "--a-press", "--a-hi", "--a-lo", "--a-tint-d", "--a-tint-l")
THEMES = ("graphite", "black", "light")
TINTED = (*THEMES, *TINT_TOKENS)  # for the two styles the tinted themes are for
ACCENTS = ("blue",) + tuple(ACCENT_TOKENS)


def root_block() -> str:
    return re.search(r":root\s*\{(.*?)\}", CSS, re.S).group(1)


def light_blocks() -> list[str]:
    """Light, as chosen, and Match phone on a light phone: two copies that must agree."""
    return re.findall(r':root\[data-theme="(?:light|system)"\]\s*\{(.*?)\}', CSS, re.S)


def black_block() -> str:
    return re.search(r':root\[data-theme="black"\]\s*\{(.*?)\}', CSS, re.S).group(1)


def accent_blocks() -> dict[str, str]:
    return dict(re.findall(r':root\[data-accent="(\w+)"\]\s*\{(.*?)\}', CSS, re.S))


def tint_block(name: str) -> str:
    return re.search(rf':root\[data-tint="{name}"\]:not\(\[data-style="larp"\]\)\s*\{{(.*?)\}}', CSS, re.S).group(1)


def is_light(theme: str) -> bool:
    return main.theme_base(theme) == "light"


def larp_blocks() -> tuple[str, str, list[str]]:
    """LARP on Graphite, on Pure black, and light (as chosen, and Match phone on a light phone)."""
    dark = re.search(r':root\[data-style="larp"\]\s*\{(.*?)\}', CSS, re.S).group(1)
    black = re.search(r':root\[data-style="larp"\]\[data-theme="black"\]\s*\{(.*?)\}', CSS, re.S).group(1)
    light = re.findall(r':root\[data-style="larp"\]\[data-theme="(?:light|system)"\]\s*\{(.*?)\}', CSS, re.S)
    return dark, black, light


def term_blocks(name: str) -> tuple[str, list[str]]:
    """One of LARP's other terminals: dark, and light twice (as chosen, and Match phone)."""
    dark = re.search(rf':root\[data-style="larp"\]\[data-term="{name}"\], :root:not\(\[data-style="larp"\]\)\[data-term="{name}"\] \.is-term\s*\{{(.*?)\}}', CSS, re.S).group(1)
    light = re.findall(rf':root\[data-style="larp"\]\[data-term="{name}"\]\[data-theme="(?:light|system)"\]\s*\{{(.*?)\}}', CSS, re.S)
    return dark, light


def lying_terminal() -> str:
    """A widget shown as terminal output in a style that is not LARP."""
    return re.search(r':root:not\(\[data-style="larp"\]\) \.is-term\s*\{(.*?)\}', CSS, re.S).group(1)


def glass_blocks() -> tuple[str, str, list[str]]:
    """Glass on Graphite, on Pure black, and light (as chosen, and Match phone on a light phone)."""
    dark = re.search(r':root\[data-style="glass"\]\s*\{(.*?)\}', CSS, re.S).group(1)
    black = re.search(r':root\[data-style="glass"\]\[data-theme="black"\]\s*\{(.*?)\}', CSS, re.S).group(1)
    light = re.findall(r':root\[data-style="glass"\]\[data-theme="(?:light|system)"\]\s*\{(.*?)\}', CSS, re.S)
    return dark, black, light


def selectors(group: str) -> list[str]:
    """A selector list split at its own commas, not those inside :is() or :has()."""
    parts, depth, current = [], 0, ""
    for char in group:
        depth += {"(": 1, ")": -1}.get(char, 0)
        if char == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    return parts + [current]


def chosen_section() -> str:
    """Section 9: the styles a person chooses, the only place for LARP's grid and the glass bars."""
    return CSS[CSS.index("9. STYLES A PERSON CHOOSES"):]


def tokens(block: str | None = None) -> dict[str, str]:
    return dict(re.findall(r"(--[\w-]+):\s*(#[0-9A-Fa-f]{6})", root_block() if block is None else block))


def palette(theme: str, accent: str, style: str = "clean", term: str = "slate") -> dict[str, str]:
    """The colours a page is drawn with in one theme, accent and style, the way the stylesheet maps them."""
    colours = dict(SPEC_TOKENS)
    tint, theme = TINT_TOKENS.get(theme, {}), main.theme_base(theme)
    colours.update({"black": BLACK_TOKENS, "light": LIGHT_TOKENS}.get(theme, {}))
    if style == "clean":
        colours.update(tint)
    # --info and --warn follow the dim text and the loss colour, unless a style sets its own
    colours.update({"--info": colours["--text-dim"], "--warn": colours["--neg"], "--warn-soft": colours["--neg-soft"]})
    if style == "larp":
        colours.update(LARP_TOKENS)
        colours.update({"black": LARP_BLACK_TOKENS, "light": LARP_LIGHT_TOKENS}.get(theme, {}))
        if term != "slate":
            colours.update((TERM_LIGHT_TOKENS if theme == "light" else TERM_TOKENS)[term])
            if theme == "black":
                colours["--bg"] = "#000000"
    if style == "glass":
        colours.update(GLASS_TOKENS)
        colours.update({"black": GLASS_BLACK_TOKENS, "light": GLASS_LIGHT_TOKENS}.get(theme, {}))
        colours.update(tint)
        colours.update({"--info": colours["--text-dim"], "--warn": colours["--neg"]})
    if accent != "blue":
        colours.update(zip(ACCENT_PARTS, ACCENT_TOKENS[accent]))
    elif style == "glass":
        colours["--a-hi"] = GLASS_OCEAN
    dark = theme != "light"
    colours["--accent"], colours["--accent-strong"] = colours["--a-fill"], colours["--a-press"]
    colours["--accent-text"] = colours["--a-hi"] if dark else colours["--a-lo"]
    colours["--accent-soft"] = colours["--a-tint-d"] if dark else colours["--a-tint-l"]
    return colours


def luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_tokens_are_exactly_the_spec_palette():
    assert tokens() == SPEC_TOKENS
    root = root_block()
    for line in ("--accent:        var(--a-fill);", "--accent-strong: var(--a-press);",
                 "--accent-text:   var(--a-hi);", "--accent-soft:   var(--a-tint-d);"):
        assert line in root, line


def test_each_theme_and_accent_is_exactly_its_palette():
    blocks = light_blocks()
    assert len(blocks) == 2
    assert all(tokens(block) == LIGHT_TOKENS for block in blocks)
    assert all("--accent-text: var(--a-lo); --accent-soft: var(--a-tint-l);" in block for block in blocks)
    assert '@media (prefers-color-scheme: light) {\n  :root[data-theme="system"]' in CSS
    assert tokens(black_block()) == BLACK_TOKENS
    found = accent_blocks()
    assert set(found) == set(ACCENT_TOKENS)
    for name, values in ACCENT_TOKENS.items():
        assert tokens(found[name]) == dict(zip(ACCENT_PARTS, values)), name
    # the swatches on Appearance are the same colours as the accents they stand for
    assert SPEC_TOKENS["--sw-blue"] == SPEC_TOKENS["--a-fill"]
    for name in ACCENT_TOKENS:
        swatch = "--sw-mono" if name == "graphite" else f"--sw-{name}"
        assert SPEC_TOKENS[swatch] == ACCENT_TOKENS[name][0], name
    # the pictures' gains and losses, and the LARP and Glass pages, are the colours they stand for
    assert (SPEC_TOKENS["--sw-pos"], SPEC_TOKENS["--sw-neg"]) == (SPEC_TOKENS["--pos"], SPEC_TOKENS["--neg"])
    assert (SPEC_TOKENS["--sw-pos-light"], SPEC_TOKENS["--sw-neg-light"]) == (LIGHT_TOKENS["--pos"], LIGHT_TOKENS["--neg"])
    assert SPEC_TOKENS["--sw-larp"] == LARP_TOKENS["--bg"] and SPEC_TOKENS["--sw-larp-light"] == LARP_LIGHT_TOKENS["--bg"]
    assert (SPEC_TOKENS["--sw-larp-amber"], SPEC_TOKENS["--sw-larp-cyan"]) == (LARP_TOKENS["--warn"], LARP_TOKENS["--info"])
    assert SPEC_TOKENS["--sw-glass"] == GLASS_TOKENS["--bg"] and SPEC_TOKENS["--sw-glass-light"] == GLASS_LIGHT_TOKENS["--bg"]
    dark, black, light = larp_blocks()
    assert tokens(dark) == LARP_TOKENS
    assert tokens(black) == LARP_BLACK_TOKENS
    assert len(light) == 2 and all(tokens(block) == LARP_LIGHT_TOKENS for block in light)
    assert '@media (prefers-color-scheme: light) {\n  :root[data-style="larp"][data-theme="system"]' in CSS
    assert set(TERM_TOKENS) == set(TERM_LIGHT_TOKENS) == set(main.TERMS) - {"slate"}
    for name in TERM_TOKENS:
        dark, light = term_blocks(name)
        assert tokens(dark) == TERM_TOKENS[name]
        assert len(light) == 2 and all(tokens(block) == TERM_LIGHT_TOKENS[name] for block in light)
        assert main.BAR_COLOURS[name] == (TERM_LIGHT_TOKENS[name]["--bg"], TERM_TOKENS[name]["--bg"])
        art = tokens(re.search(rf"\.art-in-{name} \{{(.*?)\}}", CSS).group(1))
        assert art == {"--sw-larp": TERM_TOKENS[name]["--bg"], "--sw-larp-card": TERM_TOKENS[name]["--surface"], "--sw-larp-edge": TERM_TOKENS[name]["--border-strong"],
                       "--sw-larp-grid": TERM_TOKENS[name]["--surface-3"], "--sw-larp-cyan": TERM_TOKENS[name]["--info"]}
    assert ':root[data-style="larp"][data-term][data-theme="black"] { --bg: #000000; }' in CSS
    assert tokens(lying_terminal()) == LARP_TOKENS
    dark, black, light = glass_blocks()
    assert tokens(dark) == GLASS_TOKENS
    assert tokens(black) == GLASS_BLACK_TOKENS
    assert len(light) == 2 and all(tokens(block) == GLASS_LIGHT_TOKENS for block in light)
    assert ':root[data-style="glass"][data-accent="blue"] { --a-hi: ' + GLASS_OCEAN + "; }" in CSS
    assert '@media (prefers-color-scheme: light) {\n  :root[data-style="glass"][data-theme="system"]' in CSS
    # the tinted themes: after every block they outrank by order alone, and the same page colour in the
    # status bar (main and app.js) and in the picture on Appearance
    app_js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert set(TINT_TOKENS) == set(main.TINTS) and set(main.TINTS) < set(main.THEMES)
    for name, (base, page) in main.TINTS.items():
        assert tokens(tint_block(name)) == TINT_TOKENS[name] and page == TINT_TOKENS[name]["--bg"], name
        assert CSS.index(f':root[data-tint="{name}"]:not(') > CSS.index(':root[data-style="glass"][data-theme="system"] {')
        assert f'{name}: ["{base}", "{page}"]' in app_js, name
        art = tokens(re.search(rf"\.art-in-{name} \{{(.*?)\}}", CSS).group(1))
        assert art["--sw-light" if base == "light" else "--sw-graphite"] == page and page in (art.get("--sw-glass"), art.get("--sw-glass-light")), name
    assert ':root[data-text="large"] { font-size: 112.5%; }' in CSS
    assert ':root[data-text="larger"] { font-size: 125%; }' in CSS


def test_no_colour_outside_the_token_set():
    dark, black, light = larp_blocks()
    glass_dark, glass_black, glass_light = glass_blocks()
    rest = CSS
    # longest first: Pure black's two lines are also the start of Glass's own black block
    blocks = [root_block(), black_block(), dark, black, glass_dark, glass_black]
    rest = rest.replace(":root[data-style=\"glass\"][data-accent=\"blue\"] { --a-hi: " + GLASS_OCEAN + "; }", "")
    rest = rest.replace(':root[data-style="larp"][data-term][data-theme="black"] { --bg: #000000; }', "")
    rest = re.sub(r"\.art-in-\w+ \{.*?\}", "", rest)
    for name in TERM_TOKENS:
        blocks += [term_blocks(name)[0], *term_blocks(name)[1]]
    blocks.append(lying_terminal())
    blocks += [tint_block(name) for name in TINT_TOKENS]
    for block in sorted(blocks + light_blocks() + list(accent_blocks().values()) + light + glass_light, key=len, reverse=True):
        rest = rest.replace(block, "")
    assert re.findall(r"#[0-9A-Fa-f]{3,8}\b", rest) == []
    assert re.findall(r"\b(?:rgb|rgba|hsl|hsla|oklch)\(", rest) == []
    before = rest[:rest.index("9. STYLES A PERSON CHOOSES")]
    assert "color-mix(" not in before
    assert "gradient" not in before and "backdrop-filter" not in before and "blur(" not in before


def test_grid_and_glass_only_where_a_person_chose_them():
    """LARP's grid only under LARP, Glass's light only under Glass, see-through surfaces only under
    Glass or frosted bars, and a blur costs a frame on every scroll, so it stays on what floats
    over the page (the bars, a tip, the compare bar, a sheet), never on cards or lists."""
    glass = r'\[data-(?:glass|style)="glass"\]'
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", chosen_section())
    assert rules
    for selector, body in rules:
        selector = " ".join(re.sub(r"/\*.*?\*/", "", selector, flags=re.S).split())
        if "gradient" in body:
            assert all(re.search(r"larp|glass", part) for part in selectors(selector)), selector
        if "color-mix(" in body:
            assert all(re.search(r":root[^\s]*" + glass, part) for part in selectors(selector)), selector
        if "backdrop-filter" in body:
            for part in selectors(selector):
                assert re.search(r":root[^\s]*" + glass, part), selector
                floats = re.findall(r"\.[\w-]+", part[part.rindex("]"):])
                assert floats and set(floats) <= {".topbar", ".subnav", ".tip", ".compare-bar", ".is-ready", ".sheet"}, selector
        if "backdrop-filter" in body:  # Safari before 18 reads only the prefixed one
            plain = re.findall(r"(?<!-)backdrop-filter:\s*([^;]+);", body)
            assert plain and plain == re.findall(r"-webkit-backdrop-filter:\s*([^;]+);", body), selector
        for mix in re.findall(r"color-mix\(([^()]*(?:\([^()]*\)[^()]*)*)\)", body):
            assert re.fullmatch(r"in srgb, var\(--[\w-]+\) \d+%, transparent", mix), mix
    assert "@supports ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px)))" in chosen_section()


@pytest.mark.parametrize("accent", ACCENTS)
@pytest.mark.parametrize("theme, style", [
    *((theme, style) for theme in THEMES for style in (*STYLES, *(f"larp {name}" for name in TERM_TOKENS))),
    *((theme, style) for theme in TINT_TOKENS for style in ("glass", "clean"))])
def test_all_text_colours_pass_4_5_to_1(theme, accent, style):
    style, _, term = style.partition(" ")
    palette_ = palette(theme, accent, style, term or "slate")
    backgrounds = ("--bg", "--surface", "--surface-2", "--surface-3")
    for text in ("--text", "--text-dim", "--pos", "--neg", "--p1", "--p2", "--p3", "--p4", "--accent-text",
                 "--info", "--warn"):
        for background in backgrounds:
            ratio = contrast(palette_[text], palette_[background])
            assert ratio >= 4.5, f"{text} on {background} is {ratio:.2f}:1"
    pairs = [
        ("--on-accent", "--accent"), ("--on-accent", "--accent-strong"),  # primary button, and pressed
        ("--pos", "--pos-soft"), ("--neg", "--neg-soft"),  # good / poor chips, LONG / SHORT badges
        ("--text-dim", "--pos-soft"), ("--text-dim", "--neg-soft"),  # the label on a tinted net card
        ("--accent-text", "--accent-soft"), ("--text", "--accent-soft"),  # selected tab, "watch next"
        ("--text", "--raised"),  # the chosen part of a segmented control
        ("--warn", "--warn-soft"), ("--text-dim", "--warn-soft"),  # the gap badge, a late notice
    ]
    for text, background in pairs:
        ratio = contrast(palette_[text], palette_[background])
        assert ratio >= 4.5, f"{text} on {background} is {ratio:.2f}:1"


def veils(light: bool) -> dict[str, tuple[str, float]]:
    """Glass's see-through colours, as the stylesheet mixes them: the colour and how much of it."""
    if light:
        found = re.findall(r':root\[data-style="glass"\]\[data-theme="(?:light|system)"\]:not\(\[data-lite="solid"\]\) \{(.*?)\n\s*\}', CSS, re.S)
        assert len(found) == 2 and " ".join(found[0].split()) == " ".join(found[1].split())  # as chosen, and Match phone
        body = found[0]
    else:
        body = re.search(r':root\[data-style="glass"\]:not\(\[data-lite="solid"\]\) \{(.*?)\n  \}', CSS, re.S).group(1)
    return {name: (var, int(share) / 100) for name, var, share in
            re.findall(r"(--[\w-]+): color-mix\(in srgb, var\((--[\w-]+)\) (\d+)%, transparent\);", body)}


def over(top: str, share: float, below: str) -> str:
    """A see-through colour laid on a solid one."""
    mix = [round(int(top[i:i + 2], 16) * share + int(below[i:i + 2], 16) * (1 - share)) for i in (1, 3, 5)]
    return "#" + "".join(f"{channel:02X}" for channel in mix)


@pytest.mark.parametrize("theme", TINTED)
@pytest.mark.parametrize("accent", ACCENTS)
def test_text_stays_readable_on_the_glass_itself(theme, accent):
    """The colours above are the solid fallback. This lays the real veils over the light where it is
    strongest, in every player's colour, and measures the text on what comes out."""
    colours = palette(theme, accent, "glass")
    mixes = veils(is_light(theme))
    def veil(name: str, below: str) -> str:
        var, share = mixes[name]
        return over(colours[var], share, below)
    for light in ("--lit-p1", "--lit-p2", "--lit-p3", "--lit-p4", "--lit-none"):
        share = max(mixes["--wash-1"][1], mixes["--wash-2"][1])
        lit = over(colours[light], share, colours["--bg"])
        for ground in (colours["--bg"], lit):  # far from the light, and right under it
            pane = veil("--surface", ground)
            inner = veil("--surface-2", pane)
            field = veil("--surface-3", inner)
            for text in ("--text", "--text-dim", "--pos", "--neg", "--p1", "--p2", "--p3", "--p4", "--accent-text"):
                for name, below in (("page", ground), ("pane", pane), ("panel", inner), ("chip in a panel", field),
                                    ("chip on the page", veil("--surface-3", ground))):
                    ratio = contrast(colours[text], below)
                    assert ratio >= 4.5, f"{text} on a {name} over {light} is {ratio:.2f}:1"
            for text, tint in (("--pos", "--pos-soft"), ("--neg", "--neg-soft"), ("--text", "--neg-soft"), ("--text", "--pos-soft"),
                               ("--text-dim", "--pos-soft"), ("--text-dim", "--neg-soft"), ("--accent-text", "--accent-soft"),
                               ("--text", "--raised")):
                ratio = contrast(colours[text], veil(tint, inner))
                assert ratio >= 4.5, f"{text} on {tint} over {light} is {ratio:.2f}:1"


@pytest.mark.parametrize("theme", TINTED)
@pytest.mark.parametrize("accent", ACCENTS)
def test_the_frosted_bars_stay_readable_over_a_coloured_button(theme, accent):
    """The hardest thing to scroll under the tabs is a filled button or a bright figure."""
    colours = palette(theme, accent, "glass")
    share = int(re.search(r':not\(\[data-lite\]\) \.subnav \{\s*background: color-mix\(in srgb, var\(--cover\) (\d+)%', CSS).group(1)) / 100
    for behind in ("--a-fill", "--bg", "--p1", "--p2", "--pos"):
        bar = over(colours["--cover"], share, colours[behind])
        assert contrast(colours["--text-dim"], bar) >= (4.5 if behind in ("--a-fill", "--bg") else 3), (behind, contrast(colours["--text-dim"], bar))
        assert contrast(colours["--accent-text"], bar) >= 3, (behind, contrast(colours["--accent-text"], bar))


def test_glass_has_a_solid_way_out():
    """No color-mix, no backdrop-filter, a weak phone, or a person who asks for less: never see-through text."""
    glass = chosen_section()
    assert "@media (prefers-reduced-transparency: reduce), (prefers-contrast: more)" in glass
    assert '@supports (background: color-mix(in srgb, red 50%, transparent))' in glass
    app_js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert "prefers-reduced-transparency" in app_js and "deviceMemory" in app_js and 'setAttribute("data-lite"' in app_js
    for blurred in re.findall(r"([^{}]+)\{[^{}]*[^-]backdrop-filter: blur", glass):
        for part in selectors(blurred):
            assert ":not([data-lite])" in part, part


def test_the_accent_is_kept_for_things_you_can_act_on():
    """Violet marks buttons, links, the current tab and focus; it never colours a figure."""
    for declaration in re.findall(r"([\w.\-\[\]=\"\s:,()>*#]+)\{([^{}]*var\(--accent\)[^{}]*)\}", CSS):
        selector = declaration[0]
        assert not re.search(r"\.(pos|neg|ret-big|tile dd|stats dd)", selector), selector


def test_text_faint_is_decoration_only():
    # --text-faint is 3.2:1 on --bg, so it may colour borders but never text.
    assert contrast(tokens()["--text-faint"], tokens()["--bg"]) < 4.5
    assert contrast(LIGHT_TOKENS["--text-faint"], LIGHT_TOKENS["--bg"]) < 4.5
    for declaration in re.findall(r"[\w-]+\s*:[^;{}]*var\(--text-faint\)[^;{}]*", CSS):
        prop = declaration.split(":")[0].strip()
        assert prop.startswith("border"), f"--text-faint used for '{prop}'"


def test_focus_outline_is_never_removed():
    assert ":focus-visible { outline: 2px solid var(--accent-text); outline-offset: 2px; }" in CSS
    assert not re.search(r"outline\s*:\s*(0|none)", CSS)


def test_templates_have_no_inline_styles():
    for template in TEMPLATES:
        html = template.read_text(encoding="utf-8")
        assert not re.search(r"\sstyle\s*=", html), template.name
        assert "<style" not in html, template.name


def test_one_stylesheet_link_and_the_phones_own_font():
    # San Francisco on an iPhone, Roboto on Android: nothing to download, and it is the phone's own look.
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    assert len(re.findall(r'rel="stylesheet"', base)) == 1
    assert "@import" not in CSS and "fonts.g" not in CSS + base
    root = root_block()
    assert re.search(r"--sans: -apple-system, BlinkMacSystemFont, .*Roboto", root, re.S)
    assert "--mono: ui-monospace, " in root
    # every size is in rem, so Appearance > Text size grows the whole app; inputs stay at 16px or
    # more, or iOS zooms the page into them
    assert re.findall(r"font-size:[^;]*\dpx[^;]*;", CSS) == ["font-size: max(16px, 1rem);"]


def test_every_size_and_spacing_of_type_is_one_of_the_scale():
    """Two things of the same kind cannot drift a pixel apart: sizes, line heights and letter spacing
    are named once at the top of app.css, and nothing else in the file writes its own."""
    root = root_block()
    sizes = [float(v) for v in re.findall(r"--fs-[\w-]+:\s*([\d.]+)rem", root)]
    assert len(sizes) == 12 and sizes == sorted(set(sizes)) and min(sizes) * 16 == 11  # nothing under 11px
    rest = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S).replace(re.sub(r"/\*.*?\*/", "", root, flags=re.S), "")
    allowed = {"112.5%", "125%",                                   # Appearance > Text size, on <html>
               "max(16px, 1rem)",                                  # a field, or iOS zooms the page
               "0", "0.5em",                                       # a settled row's number, the arrow before a figure
               "min(var(--fs-micro), 3.4vw)",                      # five tabs on a 320px phone
               "min(var(--fs-page-l), 16cqi)", "min(var(--fs-figure), 16cqi)"}
    for prop, name, extra in (("font-size", "fs", allowed), ("line-height", "lh", set()), ("letter-spacing", "ls", {"0"})):
        used = {v.strip() for v in re.findall(rf"(?<![\w-]){prop}:\s*([^;}}]+)", rest)}
        odd = {v for v in used - extra if not re.fullmatch(rf"var\(--{name}-[\w-]+\)", v)}
        assert not odd, (prop, odd)
        named = set(re.findall(rf"var\((--{name}-[\w-]+)\)", CSS))
        assert named <= set(re.findall(rf"(--{name}-[\w-]+):", root)), prop
    shorthand = re.findall(r"(?<![\w-])font:\s*([^;}]+)", rest)
    assert all(re.match(r"inherit$|\d{3} (var\(--fs-|max\(16px)", v.strip()) for v in shorthand), shorthand


def test_every_icon_comes_from_one_drawing_and_every_family_inks_it():
    """No icon is drawn in a template, so a family can never lack one or meet another on a page."""
    for page in (ROOT / "templates").glob("*.html"):
        text = page.read_text(encoding="utf-8")
        assert not re.search(r'class="(?:tab|list|back)-icon|class="list-chevron', text), page.name
        for name in re.findall(r"\bicon\('(\w+)'", text):
            assert name in icons.ICONS, (page.name, name)
    for name, (outline, area, marks) in icons.ICONS.items():
        for path in filter(None, (outline, area, marks)):
            assert re.fullmatch(r"[MmLlHhVvAaCcZz0-9. ,-]+", path), name
        assert not marks or area, f"{name} has marks with nothing under them"
        assert all(len(part) < 2 or part[-1] in "zZ" for part in re.findall(r"M[^M]+", area)), f"{name}: an area is a closed shape"
    parts = {"--icon-pen", "--icon-cap", "--icon-join", "--icon-area", "--icon-mark"}
    for family in icons.FAMILIES:
        if family != "auto":  # auto is the style's own: round in Glass and Clean, square in LARP
            body = re.search(rf"[^\n]*\.icons-{family} \{{(.*?)\}}", CSS).group(1)
            assert set(re.findall(r"(--icon-[\w]+):", body)) == parts, family
    assert ':root[data-style="larp"][data-icons="auto"], .icons-sharp' in CSS
    assert re.search(r"\.icon, \.tool-icon \{[^}]*stroke-width: calc\(var\(--icon-pen\) \* 24 / var\(--icon-size, 20\)\)", CSS)
    drawn = str(icons.icon("desk", "tab-icon"))
    assert drawn.count("<path") == 3 and 'aria-hidden="true"' in drawn


def test_viewport_and_safe_areas():
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    # the keyboard shrinks the layout on Android, so bottom-pinned controls stay above it; zoom stays on
    assert 'content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content"' in base
    assert "user-scalable" not in base and "maximum-scale" not in base
    for inset in ("top", "bottom", "left", "right"):
        assert f"env(safe-area-inset-{inset})" in CSS


def test_deltas_always_have_a_sign_and_two_decimals():
    assert present.pct(Decimal("4.214")) == "+4.21%"
    assert present.pct(Decimal("-1.075")) == "−1.08%"
    assert present.pct(Decimal("0")) == "0.00%"
    assert present.pct(Decimal("0.004")) == "0.00%"
    assert present.pct(None) == "—"
    assert present.signed(Decimal("1234.5")) == "+1,234.50"
    assert [present.sign_class(v) for v in (Decimal("4.2"), Decimal("-1"), Decimal("0.001"), None)] == [
        "pos", "neg", "zero", "none"
    ]
    assert present.money(Decimal("100244")) == "100,244.00"
    assert present.price(Decimal("232.1000000000")) == "232.10"
    assert present.price(Decimal("0.0000123400")) == "0.00001234"
    assert present.number(Decimal("50.0000000000")) == "50"


def test_sparkline_geometry():
    spark = present.sparkline([Decimal("1"), Decimal("-1"), None, Decimal("2")])
    assert spark["path"].startswith("M") and spark["path"].count("M") == 1 and spark["path"].count("L") == 1
    assert len(spark["dots"]) == 1  # the week after a gap has no neighbour to join
    assert 0 < spark["zero_y"] < spark["height"]
    ys = [float(n) for n in re.findall(r"[ML][\d.]+ ([\d.]+)", spark["path"])]
    assert ys[0] < spark["zero_y"] < ys[1]  # +1 is above the zero line, -1 below
    empty = present.sparkline([None, None])
    assert empty["path"] == "" and empty["dots"] == [] and empty["empty"]


def test_player_colours_come_from_tokens_only():
    assert present.player_token("p2") == "p2"
    assert present.player_token("#ff00ff") == "p1"  # an unknown value never reaches the page
    for token in present.PLAYER_TOKENS:  # every identity colour has a token and a class
        assert f"--{token}" in SPEC_TOKENS and f".pc-{token} {{ --pc: var(--{token}); }}" in CSS
    assert present.next_player_token(["p1", "p2"]) == "p3"
    assert present.next_player_token(["p1", "p2", "p3", "p4"]) == "p1"  # a fifth player shares sand
    assert present.next_player_token(["p1", "p2", "p3", "p4", "p1"]) == "p2"


def test_manifest_matches_tokens_and_icons_exist():
    manifest = json.loads((ROOT / "static" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/start"  # the tab chosen in Appearance (app/main.py)
    assert manifest["id"] == "/"  # unchanged, so an installed app stays the same app
    assert manifest["name"] and manifest["short_name"]
    assert manifest["background_color"] == SPEC_TOKENS["--bg"]
    assert manifest["theme_color"] == SPEC_TOKENS["--bg"]  # the top bar sits on the page colour
    for icon in manifest["icons"]:
        path = ROOT / icon["src"].lstrip("/")
        size = int(icon["sizes"].split("x")[0])
        assert Image.open(path).size == (size, size)
    assert Image.open(ROOT / "static" / "icons" / "icon-180.png").size == (180, 180)


def test_service_worker_caches_only_stylesheet_fonts_and_icons():
    worker = (ROOT / "static" / "sw.js").read_text(encoding="utf-8")
    precache = re.search(r"const PRECACHE = \[(.*?)\];", worker, re.S).group(1)
    entries = re.findall(r'"([^"]+)"', precache)
    assert entries and all(e.startswith(("/static/app.css", "/static/icons/", "/favicon.ico")) for e in entries)
    # Navigations and data requests fall through to the network untouched. (A tap on a push
    # alert does take the open app to the alert's page, client.navigate, outside the fetch handler.)
    assert "!isStaticAsset(new URL(request.url))" in worker
    fetch_handler = worker[worker.index('addEventListener("fetch"'):worker.index("/* Push alerts")]
    assert "navigate" not in fetch_handler and "text/html" not in worker
    assert "client.navigate(target)" in worker[worker.index("/* Push alerts"):]


def test_button_labels_stay_on_one_line():
    # "Rena / me" on the admin page (2026-12-13): the body breaks long text anywhere and a
    # button clips its contents, so a tight row split the label. Buttons opt out of both.
    rule = re.search(r"\.btn, \.btn-link, \.seg-item, \.pick \{([^}]*)\}", CSS).group(1)
    assert "white-space: nowrap" in rule and "flex-shrink: 0" in rule and "max-width: 100%" in rule
    for row in (".admin-actions", ".actions", ".confirm-bar", ".setting-save"):  # rows of buttons wrap whole buttons
        assert "flex-wrap: wrap" in re.search(re.escape(row) + r" \{([^}]*)\}", CSS).group(1), row


def test_chart_geometry_draws_only_the_figures_given():
    """The Breakdown's charts and the scoreboard's bars are drawings of figures app/analysis.py
    already made: nothing is worked out here but where each one goes."""
    chart = present.bars([Decimal("50"), Decimal("-25"), None, Decimal("0")])
    assert [b["sign"] for b in chart["bars"]] == ["pos", "neg", "zero"]
    up, down, flat = chart["bars"]
    assert up["y"] + up["h"] == chart["zero_y"] and down["y"] == chart["zero_y"]  # above and below the line
    assert up["h"] == pytest.approx(2 * down["h"], rel=0.01) and flat["h"] == 1.0  # to scale; zero is a hairline
    assert up["x"] < down["x"] < flat["x"] and not chart["empty"]
    assert present.bars([None])["empty"] and present.bars([])["bars"] == []
    lone = present.bars([Decimal("-290")])
    assert lone["bars"][0]["w"] <= lone["width"] / 9 + 0.01  # a single trip stays a bar
    assert lone["bars"][0]["x"] + lone["bars"][0]["w"] / 2 == pytest.approx(lone["width"] / 2, abs=0.05)  # centred

    curve = present.equity_curve(Decimal("1000"), [Decimal("100"), Decimal("-300"), Decimal("50")])
    ys = [float(n) for n in re.findall(r"[ML][\d.]+ ([\d.]+)", curve["line"])]
    assert len(ys) == 4 and curve["base_y"] == ys[0]  # the start, then one level per trip
    assert ys[1] < ys[0] < ys[3] < ys[2]  # 1100 highest, 800 lowest (smaller y is higher)
    assert curve["last"] == "neg" and curve["area"].endswith("Z")
    assert present.equity_curve(None, [Decimal("1")])["empty"] and present.equity_curve(Decimal("1"), [])["empty"]

    pair = present.compare_bars([Decimal("2"), Decimal("-1"), None])
    assert pair[0] == {"x": 100.0, "w": 100.0, "sign": "pos"}  # the larger move reaches the edge
    assert pair[1] == {"x": 50.0, "w": 50.0, "sign": "neg"} and pair[2] is None
    assert present.compare_bars([Decimal("0")])[0]["w"] > 0  # a flat week still shows a sliver
    assert [present.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd"]


def test_busy_buttons_leave_table_cells_alone():
    """Trade cells carry data-label (the headings of a phone's trade cards). The busy-button reset
    once restored every [data-label] element on pageshow, so each figure became its column name."""
    js = Path("static/app.js").read_text(encoding="utf-8")
    assert 'querySelectorAll("[data-label]")' not in js
    assert 'querySelectorAll("[data-busy][data-idle]")' in js and 'setAttribute("data-idle"' in js
    assert 'setAttribute("data-label"' not in js
