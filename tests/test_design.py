"""Checks that hold the frontend to the art direction: tokens, contrast, formatting, PWA."""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest
from PIL import Image

from app import present

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "app.css").read_text(encoding="utf-8")
TEMPLATES = sorted((ROOT / "templates").glob("*.html"))

# The palette (2026-12-13, the Apple-style redesign the players asked for): Graphite greys in even
# steps, green for gains, a soft red for losses, sand and sky for the first two players (peach and
# pistachio for a third and fourth), and one accent for what can be pressed, Blue unless the person
# picks another in Appearance. The swatches show every choice on the Appearance page at once.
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
    "--sw-card-dark": "#1C1C1E", "--sw-card-light": "#FFFFFF", "--sw-blue": "#0066CC", "--sw-violet": "#7559D1",
    "--sw-green": "#1E7B3C", "--sw-orange": "#B9480C", "--sw-pink": "#C8255E", "--sw-mono": "#636366",
    "--sw-larp": "#06080B", "--sw-larp-card": "#0C1116", "--sw-larp-edge": "#2A3540", "--sw-larp-grid": "#161D25",
    "--sw-amber": "#FFB547", "--sw-cyan": "#3FD0FF",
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
    "orange": ("#B9480C", "#A03E0A", "#FFB061", "#A03E0A", "#33200F", "#FBEADD"),
    "pink": ("#C8255E", "#AE1F51", "#FF8DB3", "#AE1F51", "#3A1525", "#FBE6EE"),
    "graphite": ("#636366", "#545458", "#C7C7CC", "#545458", "#333336", "#E8E8ED"),
}
# LARP, the trading-terminal style (app.css section 9): blue-black greys, a faint grid, brighter
# player colours (amber, cyan, magenta, lime). Each theme has its own copy; the same 4.5:1 rule.
LARP_TOKENS = {
    "--bg": "#06080B", "--surface": "#0C1116", "--surface-2": "#10161C", "--surface-3": "#161D25",
    "--raised": "#26303B", "--border": "#1B232C", "--border-strong": "#2A3540",
    "--text": "#E6EDF3", "--text-dim": "#8E9BA9", "--text-faint": "#2E3A46",
    "--pos": "#2EE6A0", "--pos-soft": "#082519", "--neg": "#FF6B80", "--neg-soft": "#2C0C14",
    "--p1": "#FFB547", "--p2": "#3FD0FF", "--p3": "#FF85DE", "--p4": "#B4F04D", "--grid": "#0D1218",
}
LARP_BLACK_TOKENS = {"--bg": "#000000", "--grid": "#0D1218"}
LARP_LIGHT_TOKENS = {
    "--bg": "#EEF1F4", "--surface": "#FFFFFF", "--surface-2": "#F6F8FA", "--surface-3": "#E8ECF0",
    "--raised": "#FFFFFF", "--border": "#D8DEE4", "--border-strong": "#C3CBD3",
    "--text": "#0D1319", "--text-dim": "#4F5B67", "--text-faint": "#B9C2CB",
    "--pos": "#08703F", "--pos-soft": "#E2F5EC", "--neg": "#BE1E3D", "--neg-soft": "#FCE8EC",
    "--p1": "#8A5300", "--p2": "#00668A", "--p3": "#A0287D", "--p4": "#4A6B00", "--grid": "#E2E7EC",
}
STYLES = ("clean", "larp")
ACCENT_PARTS = ("--a-fill", "--a-press", "--a-hi", "--a-lo", "--a-tint-d", "--a-tint-l")
THEMES = ("graphite", "black", "light")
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


def larp_blocks() -> tuple[str, str, list[str]]:
    """LARP on Graphite, on Pure black, and light (as chosen, and Match phone on a light phone)."""
    dark = re.search(r':root\[data-style="larp"\]\s*\{(.*?)\}', CSS, re.S).group(1)
    black = re.search(r':root\[data-style="larp"\]\[data-theme="black"\]\s*\{(.*?)\}', CSS, re.S).group(1)
    light = re.findall(r':root\[data-style="larp"\]\[data-theme="(?:light|system)"\]\s*\{(.*?)\}', CSS, re.S)
    return dark, black, light


def chosen_section() -> str:
    """Section 9: the styles a person chooses, the only place for LARP's grid and the glass bars."""
    return CSS[CSS.index("9. STYLES A PERSON CHOOSES"):]


def tokens(block: str | None = None) -> dict[str, str]:
    return dict(re.findall(r"(--[\w-]+):\s*(#[0-9A-Fa-f]{6})", root_block() if block is None else block))


def palette(theme: str, accent: str, style: str = "clean") -> dict[str, str]:
    """The colours a page is drawn with in one theme, accent and style, the way the stylesheet maps them."""
    colours = dict(SPEC_TOKENS)
    colours.update({"black": BLACK_TOKENS, "light": LIGHT_TOKENS}.get(theme, {}))
    if style == "larp":
        colours.update(LARP_TOKENS)
        colours.update({"black": LARP_BLACK_TOKENS, "light": LARP_LIGHT_TOKENS}.get(theme, {}))
    if accent != "blue":
        colours.update(zip(ACCENT_PARTS, ACCENT_TOKENS[accent]))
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
    for name, swatch in (("violet", "--sw-violet"), ("green", "--sw-green"), ("orange", "--sw-orange"),
                         ("pink", "--sw-pink"), ("graphite", "--sw-mono")):
        assert SPEC_TOKENS[swatch] == ACCENT_TOKENS[name][0], name
    dark, black, light = larp_blocks()
    assert tokens(dark) == LARP_TOKENS
    assert tokens(black) == LARP_BLACK_TOKENS
    assert len(light) == 2 and all(tokens(block) == LARP_LIGHT_TOKENS for block in light)
    assert '@media (prefers-color-scheme: light) {\n  :root[data-style="larp"][data-theme="system"]' in CSS
    assert ':root[data-text="large"] { font-size: 112.5%; }' in CSS
    assert ':root[data-text="larger"] { font-size: 125%; }' in CSS


def test_no_colour_outside_the_token_set():
    dark, black, light = larp_blocks()
    rest = CSS.replace(root_block(), "").replace(black_block(), "").replace(dark, "").replace(black, "")
    for block in light_blocks() + list(accent_blocks().values()) + light:
        rest = rest.replace(block, "")
    assert re.findall(r"#[0-9A-Fa-f]{3,8}\b", rest) == []
    assert re.findall(r"\b(?:rgb|rgba|hsl|hsla|oklch)\(", rest) == []
    before = rest[:rest.index("9. STYLES A PERSON CHOOSES")]
    assert "color-mix(" not in before
    assert "gradient" not in before and "backdrop-filter" not in before and "blur(" not in before


def test_grid_and_glass_only_where_a_person_chose_them():
    """LARP's grid only under LARP, the glass only under Glass bars, and a blur costs a frame on every
    scroll, so it stays on the bars (and the tip), never on cards or lists."""
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", chosen_section())
    assert rules
    for selector, body in rules:
        selector = " ".join(selector.split())
        if "gradient" in body:
            assert "larp" in selector or "terminal" in selector, selector
        if "backdrop-filter" in body or "color-mix(" in body:
            assert ':root[data-glass="glass"]' in selector, selector
            assert re.search(r":root\[data-glass=\"glass\"\][^,]*\.(topbar|subnav|tip)\b", selector), selector
        if "backdrop-filter" in body:  # Safari before 18 reads only the prefixed one
            plain = re.findall(r"(?<!-)backdrop-filter:\s*([^;]+);", body)
            assert plain and plain == re.findall(r"-webkit-backdrop-filter:\s*([^;]+);", body), selector
        for mix in re.findall(r"color-mix\(([^()]*(?:\([^()]*\)[^()]*)*)\)", body):
            assert re.fullmatch(r"in srgb, var\(--[\w-]+\) \d+%, transparent", mix), mix
    assert "@supports ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px)))" in chosen_section()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("accent", ACCENTS)
@pytest.mark.parametrize("style", STYLES)
def test_all_text_colours_pass_4_5_to_1(theme, accent, style):
    palette_ = palette(theme, accent, style)
    for text in ("--text", "--text-dim", "--pos", "--neg", "--p1", "--p2", "--p3", "--p4", "--accent-text"):
        for background in ("--bg", "--surface", "--surface-2", "--surface-3"):
            ratio = contrast(palette_[text], palette_[background])
            assert ratio >= 4.5, f"{text} on {background} is {ratio:.2f}:1"
    pairs = [
        ("--on-accent", "--accent"), ("--on-accent", "--accent-strong"),  # primary button, and pressed
        ("--pos", "--pos-soft"), ("--neg", "--neg-soft"),  # good / poor chips, LONG / SHORT badges
        ("--text-dim", "--pos-soft"), ("--text-dim", "--neg-soft"),  # the label on a tinted net card
        ("--accent-text", "--accent-soft"), ("--text", "--accent-soft"),  # selected tab, "watch next"
        ("--text", "--raised"),  # the chosen part of a segmented control
    ]
    for text, background in pairs:
        ratio = contrast(palette_[text], palette_[background])
        assert ratio >= 4.5, f"{text} on {background} is {ratio:.2f}:1"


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
