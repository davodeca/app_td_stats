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

# The palette the players asked for (2026-11-21, revised the same day): zinc greys
# close in tone, emerald for gains, muted rose for losses, sand and sky for the first
# two players (peach and pistachio for a third and fourth, added when the battle opened
# to more players on 2026-12-12), one soft violet accent for what can be pressed.
# PROMPT.md's original art direction had no accent; the code wins.
SPEC_TOKENS = {
    "--bg": "#09090B", "--surface": "#131316", "--surface-2": "#1A1A1E", "--surface-3": "#232328",
    "--border": "#232328", "--border-strong": "#34343B",
    "--text": "#F4F4F5", "--text-dim": "#A1A1AA", "--text-faint": "#52525B",
    "--pos": "#34D399", "--pos-soft": "#0E2620", "--neg": "#F47A8E", "--neg-soft": "#2E161B",
    "--p1": "#E6BB76", "--p2": "#81C5E8", "--p3": "#EFA683", "--p4": "#C4D68C",
    "--accent": "#7559D1", "--accent-strong": "#664ABF", "--accent-text": "#C1B5F7",
    "--accent-soft": "#252038", "--on-accent": "#FFFFFF",
}


# Light, added 2026-12-13 when the players asked for appearance settings. Dark stays the
# default and the app's own look; light keeps the same rules (zinc, 4.5:1 text, one violet).
LIGHT_TOKENS = {
    "--bg": "#F4F4F5", "--surface": "#FFFFFF", "--surface-2": "#F7F7F8", "--surface-3": "#EBEBEE",
    "--border": "#E4E4E7", "--border-strong": "#D4D4D8",
    "--text": "#18181B", "--text-dim": "#56565F", "--text-faint": "#C4C4CC",
    "--pos": "#047857", "--pos-soft": "#E3F4EC", "--neg": "#B4324F", "--neg-soft": "#FBE9ED",
    "--p1": "#8A5D14", "--p2": "#1D6A93", "--p3": "#A44D27", "--p4": "#526C16",
    "--accent": "#7559D1", "--accent-strong": "#664ABF", "--accent-text": "#5A3EBF",
    "--accent-soft": "#ECE7FB", "--on-accent": "#FFFFFF",
}


def root_block() -> str:
    return re.search(r":root\s*\{(.*?)\}", CSS, re.S).group(1)


def light_blocks() -> list[str]:
    """Light, as chosen, and Match phone on a light phone: two copies that must agree."""
    return re.findall(r':root\[data-theme="(?:light|system)"\]\s*\{(.*?)\}', CSS, re.S)


def tokens(block: str | None = None) -> dict[str, str]:
    return dict(re.findall(r"(--[\w-]+):\s*(#[0-9A-Fa-f]{6})", root_block() if block is None else block))


def luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_tokens_are_exactly_the_spec_palette():
    assert tokens() == SPEC_TOKENS


def test_light_tokens_are_exactly_the_light_palette_in_both_places():
    blocks = light_blocks()
    assert len(blocks) == 2
    assert all(tokens(block) == LIGHT_TOKENS for block in blocks)
    assert '@media (prefers-color-scheme: light) {\n  :root[data-theme="system"]' in CSS


def test_no_colour_outside_the_token_set():
    rest = CSS.replace(root_block(), "")
    for block in light_blocks():
        rest = rest.replace(block, "")
    assert re.findall(r"#[0-9A-Fa-f]{3,8}\b", rest) == []
    assert re.findall(r"\b(?:rgb|rgba|hsl|hsla|oklch|color-mix)\(", rest) == []
    assert "gradient" not in rest and "backdrop-filter" not in rest and "blur(" not in rest


@pytest.mark.parametrize("palette_name", ["dark", "light"])
def test_all_text_colours_pass_4_5_to_1(palette_name):
    palette = tokens() if palette_name == "dark" else LIGHT_TOKENS
    for text in ("--text", "--text-dim", "--pos", "--neg", "--p1", "--p2", "--p3", "--p4", "--accent-text"):
        for background in ("--bg", "--surface", "--surface-2", "--surface-3"):
            ratio = contrast(palette[text], palette[background])
            assert ratio >= 4.5, f"{text} on {background} is {ratio:.2f}:1"
    pairs = [
        ("--on-accent", "--accent"), ("--on-accent", "--accent-strong"),  # primary button, and pressed
        ("--pos", "--pos-soft"), ("--neg", "--neg-soft"),  # good / poor chips, LONG / SHORT badges
        ("--text-dim", "--pos-soft"), ("--text-dim", "--neg-soft"),  # the label on a tinted net card
        ("--accent-text", "--accent-soft"), ("--text", "--accent-soft"),  # selected tab, "watch next"
    ]
    for text, background in pairs:
        ratio = contrast(palette[text], palette[background])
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


def test_one_stylesheet_link_two_font_families_two_weights():
    base = (ROOT / "templates" / "base.html").read_text(encoding="utf-8")
    assert len(re.findall(r'rel="stylesheet"', base)) == 1
    imports = re.findall(r"@import url\(\"([^\"]+)\"\)", CSS)
    assert len(imports) == 1
    assert re.findall(r"family=([^:&]+):wght@([\d;]+)", imports[0]) == [
        ("IBM+Plex+Mono", "400;600"), ("IBM+Plex+Sans", "400;600"),
    ]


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
    assert manifest["start_url"] == "/"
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
    # Navigations and data requests fall through to the network untouched.
    assert "!isStaticAsset(new URL(request.url))" in worker
    assert "navigate" not in worker and "text/html" not in worker


def test_button_labels_stay_on_one_line():
    # "Rena / me" on the admin page (2026-12-13): the body breaks long text anywhere and a
    # button clips its contents, so a tight row split the label. Buttons opt out of both.
    rule = re.search(r"\.btn, \.btn-link, \.seg-item, \.pick \{([^}]*)\}", CSS).group(1)
    assert "white-space: nowrap" in rule and "flex-shrink: 0" in rule and "max-width: 100%" in rule
    for row in (".admin-actions", ".actions", ".confirm-bar", ".setting-save"):  # rows of buttons wrap whole buttons
        assert "flex-wrap: wrap" in re.search(re.escape(row) + r" \{([^}]*)\}", CSS).group(1), row
