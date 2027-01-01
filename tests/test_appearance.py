"""Appearance (theme, accent, style, bars, spacing, text size, motion and the first tab, kept on
the device), and pages fetching the tabs themselves. No database: the sign-in guard is stood in for."""
from __future__ import annotations

import json
from pathlib import Path
import warnings
from types import SimpleNamespace

from starlette.requests import Request

with warnings.catch_warnings():  # starlette's notice about its httpx-based client; not ours to fix
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from app import main
from app.auth import Viewer
from app.main import app, appearance_of, current_viewer


def signed_in(viewer: Viewer):
    def guard(request: Request) -> Viewer:
        request.state.viewer = viewer
        return viewer
    return guard


def test_only_known_words_leave_the_cookie():
    # The value is written into an attribute of <html>: anything else falls back to the default.
    default = {"theme": "dark", "accent": "blue", "text": "standard", "motion": "system", "style": "glass",
               "glass": "solid", "density": "comfortable", "start": "week", "icon": "graphite", "icons": "auto",
               "term": "slate", "face": "mono", "frame": "panes", "screen": "grid"}
    assert appearance_of(SimpleNamespace(cookies={})) == default
    chosen = {"tb-theme": "black", "tb-accent": "violet", "tb-text": "larger", "tb-motion": "reduced",
              "tb-style": "larp", "tb-glass": "glass", "tb-density": "compact", "tb-start": "submit",
              "tb-icon": "mono", "tb-icons": "duo", "tb-term": "amber", "tb-face": "mixed", "tb-frame": "boxes", "tb-screen": "scan"}
    assert appearance_of(SimpleNamespace(cookies=chosen)) == {
        "theme": "black", "accent": "violet", "text": "larger", "motion": "reduced", "style": "larp",
        "glass": "glass", "density": "compact", "start": "submit", "icon": "mono", "icons": "duo",
        "term": "amber", "face": "mixed", "frame": "boxes", "screen": "scan"}
    assert appearance_of(SimpleNamespace(cookies={"tb-theme": "system"}))["theme"] == "system"
    for bad in ('light" onload="x', "Light", "", "dark ", "<script>", "red", "LARP", "week/../admin"):
        cookies = {name: bad for name, _ in main.APPEARANCE.values()}
        assert appearance_of(SimpleNamespace(cookies=cookies)) == default, bad
    assert main.appearance_summary(default) == "Graphite, Ocean"
    assert main.appearance_summary(dict(default, theme="black", text="large")) == "Pure black, Ocean, Large text"
    assert main.appearance_summary(dict(default, style="larp", glass="glass")) == "Graphite, LARP, Frosted bars, Ocean"
    assert main.appearance_summary(dict(default, style="clean")) == "Graphite, Clean, Ocean"
    # Glass, the default, has frosted bars of its own, so they are not named
    assert main.appearance_summary(dict(default, glass="glass", accent="teal")) == "Graphite, Teal"


def test_saving_sets_only_known_values_for_a_long_while():
    app.dependency_overrides[current_viewer] = signed_in(Viewer(1, "Ann", False, "p1"))
    try:
        client = TestClient(app, follow_redirects=False)
        saved = client.post("/appearance", data={"theme": "light", "accent": "pink", "text": "large",
                                                  "motion": "reduced"})
        assert saved.status_code == 303 and saved.headers["location"] == "/appearance?saved=1"
        cookies = saved.headers.get_list("set-cookie")
        assert any(c.startswith("tb-theme=light;") for c in cookies), cookies
        assert any(c.startswith("tb-motion=reduced;") for c in cookies), cookies
        assert any(c.startswith("tb-accent=pink;") for c in cookies), cookies
        assert any(c.startswith("tb-text=large;") for c in cookies), cookies
        assert all("Max-Age=34560000" in c and "SameSite=lax" in c and "Path=/" in c for c in cookies), cookies

        refused = client.post("/appearance", data={"theme": '"><b>', "accent": "red", "text": "huge",
                                                    "motion": "fast", "style": "neon", "glass": "frosted",
                                                    "density": "tiny", "start": "/admin", "preset": "hack"})
        assert refused.status_code == 303 and refused.headers.get_list("set-cookie") == []
    finally:
        app.dependency_overrides.pop(current_viewer, None)


def test_saving_needs_a_sign_in():
    away = TestClient(app, follow_redirects=False).post("/appearance", data={"theme": "light"})
    assert away.status_code == 303 and away.headers["location"].startswith("/login")


def test_tabs_are_fetched_by_the_page_itself_not_by_speculation_rules():
    """Pages swap in place now (static/app.js, section 14) and fetch the other tabs themselves,
    so Chrome's speculation rules would only fetch every tab a second time."""
    client = TestClient(app)
    assert client.get("/speculation-rules.json").status_code in (303, 404)
    assert "speculation-rules" not in client.get("/login").headers
    assert "speculation-rules" not in client.get("/install").headers


def test_settings_needs_a_sign_in_and_pages_load_nothing_from_elsewhere():
    away = TestClient(app, follow_redirects=False).get("/settings")
    assert away.status_code == 303 and away.headers["location"].startswith("/login")
    # The font is the phone's own: no page may fetch styles or fonts from another site.
    login = TestClient(app).get("/login")
    policy = login.headers["content-security-policy"]
    assert "style-src 'self';" in policy and "font-src 'self';" in policy and "googleapis" not in policy


def test_install_offers_hide_inside_the_installed_app():
    # The Android app reports display-mode standalone (checked on an Android 15 emulator, 2026-12-13).
    root = Path(__file__).resolve().parent.parent
    css = (root / "static" / "app.css").read_text(encoding="utf-8")
    assert "@media (display-mode: standalone) { .list-install, .login-install { display: none; } }" in css
    assert 'class="field-hint login-install"' in (root / "templates" / "login.html").read_text(encoding="utf-8")


def test_chrome_with_the_android_app_on_the_phone_offers_no_second_copy():
    """The user ended up with the Android app and a copy Chrome installed from the site, side by
    side and both called TradeBattle (2026-12-13). The manifest names the app, so Chrome can tell
    the page it is installed (the app's asset_statements point back at the site), and then the
    site's install offers go. tests/js/app_behaviour.js runs the script itself."""
    from app import widget

    root = Path(__file__).resolve().parent.parent
    manifest = json.loads((root / "static" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["related_applications"] == [{"platform": "play", "id": widget.ANDROID_PACKAGE}]
    assert manifest["prefer_related_applications"] is False  # an iPhone or a phone without the app still installs
    strings = (root / "android" / "app" / "src" / "main" / "res" / "values" / "strings.xml").read_text(encoding="utf-8")
    assert "asset_statements" in strings and "https://tradebattle-4c7k.onrender.com" in strings
    css = (root / "static" / "app.css").read_text(encoding="utf-8")
    assert ':root[data-app="installed"] .login-install,' in css
    js = (root / "static" / "app.js").read_text(encoding="utf-8")
    assert 'app.id === "com.tradebattle.app"' in js and "appOnPhone();" in js
    assert "data-app-here hidden" in (root / "templates" / "install.html").read_text(encoding="utf-8")


def test_a_preset_sets_its_whole_look_and_leaves_the_rest():
    app.dependency_overrides[current_viewer] = signed_in(Viewer(1, "Ann", False, "p1"))
    try:
        client = TestClient(app, follow_redirects=False)
        # The radios sent with it say otherwise: the preset's own look wins, the accent is kept.
        saved = client.post("/appearance", data={"preset": "terminal", "theme": "light", "style": "clean",
                                                  "accent": "green"})
        cookies = {c.split("=")[0]: c.split("=")[1].split(";")[0] for c in saved.headers.get_list("set-cookie")}
        assert cookies == {"tb-theme": "black", "tb-style": "larp", "tb-glass": "solid", "tb-density": "compact",
                           "tb-accent": "green", "tb-term": "slate", "tb-face": "mixed", "tb-frame": "panes", "tb-screen": "grid"}
        first = main.PRESETS["standard"]["look"]  # what a new device gets is a ready-made look too
        assert first == {key: main.APPEARANCE[key][1][0] for key in first}
        for name, preset in main.PRESETS.items():
            terminal = {"term", "face", "frame", "screen"} if preset["look"]["style"] == "larp" else set()
            assert set(preset["look"]) == {"theme", "style", "glass", "density"} | terminal, name
            for key, value in preset["look"].items():
                assert value in main.APPEARANCE[key][1], (name, key)
    finally:
        app.dependency_overrides.clear()


def test_the_installed_app_opens_on_the_chosen_tab():
    manifest = json.loads(Path("static/manifest.json").read_text(encoding="utf-8"))
    assert manifest["start_url"] == "/start"
    client = TestClient(app, follow_redirects=False)
    # Signed out: sign in first, then back here, then on to the tab.
    assert client.get("/start").headers["location"] == "/login?next=%2Fstart"
    app.dependency_overrides[current_viewer] = signed_in(Viewer(1, "Ann", False, "p1"))
    try:
        assert client.get("/start").headers["location"] == "/"
        for start, path in (("submit", "/submit"), ("challenge", "/challenges"), ("breakdown", "/breakdown"), ("history", "/history"),
                            ("week", "/"), ("https://evil.example", "/")):
            client.cookies.set("tb-start", start)
            response = client.get("/start")
            assert response.status_code == 303 and response.headers["location"] == path, start
    finally:
        app.dependency_overrides.clear()
    assert set(main.START_PATHS) == set(main.STARTS) == set(main.START_NAMES)


def test_the_page_carries_every_choice_on_html():
    app.dependency_overrides[current_viewer] = signed_in(Viewer(1, "Ann", False, "p1"))
    try:
        client = TestClient(app)
        for name, value in (("tb-style", "larp"), ("tb-glass", "glass"), ("tb-density", "compact"),
                            ("tb-theme", "light")):
            client.cookies.set(name, value)
        html = client.get("/install").text
        assert 'data-style="larp" data-glass="glass" data-density="compact"' in html
        assert '<meta name="theme-color" content="#EEF1F4">' in html   # LARP's own light page colour
        client.cookies.set("tb-term", "amber")
        html = client.get("/install").text
        assert 'data-term="amber" data-face="mono" data-frame="panes" data-screen="grid"' in html
        assert '<meta name="theme-color" content="#F4EDE0">' in html   # and that of its amber monitor
    finally:
        app.dependency_overrides.clear()


def test_the_home_screen_icon_follows_the_choice():
    from PIL import Image
    for icon in main.ICONS:
        path = Path("static/icons") / main.icon_file(icon)
        assert Image.open(path).size == (180, 180), icon
    assert main.icon_file("graphite") == "icon-180.png"
    client = TestClient(app)
    plain = client.get("/apple-touch-icon.png")
    assert plain.status_code == 200 and plain.content == Path("static/icons/icon-180.png").read_bytes()
    client.cookies.set("tb-icon", "glass")
    assert client.get("/apple-touch-icon.png").content == Path("static/icons/icon-180-glass.png").read_bytes()
    client.cookies.set("tb-icon", "../../app/main")
    assert client.get("/apple-touch-icon.png").content == plain.content
    client.cookies.set("tb-icon", "light")
    html = client.get("/install").text
    assert '<link rel="apple-touch-icon" sizes="180x180" href="/static/icons/icon-180-light.png">' in html


def test_reset_puts_the_look_back_and_leaves_the_first_tab_and_icon():
    app.dependency_overrides[current_viewer] = signed_in(Viewer(1, "Ann", False, "p1"))
    try:
        client = TestClient(app, follow_redirects=False)
        # The radios sent with it (as the form sends them without JavaScript) say otherwise: reset wins.
        saved = client.post("/appearance", data={"reset": "1", "theme": "light", "accent": "pink", "style": "glass",
                                                  "glass": "glass", "density": "compact", "text": "larger",
                                                  "motion": "reduced", "start": "history", "icon": "mono"})
        assert saved.status_code == 303
        cookies = {c.split("=")[0]: c.split("=")[1].split(";")[0] for c in saved.headers.get_list("set-cookie")}
        assert cookies == {"tb-theme": "dark", "tb-accent": "blue", "tb-text": "standard", "tb-motion": "system",
                           "tb-style": "glass", "tb-glass": "solid", "tb-density": "comfortable",
                           "tb-start": "history", "tb-icon": "mono", "tb-icons": "auto",

                           "tb-term": "slate", "tb-face": "mono", "tb-frame": "panes", "tb-screen": "grid"}
        # The page needs the database (scripts/check_pages.py renders it); the button is in its template.
        page = Path("templates/appearance.html").read_text(encoding="utf-8")
        assert 'name="reset" value="1" data-reset' in page and "reset_keys" in page
        assert set(main.RESET_KEYS) == {"theme", "accent", "icons", "text", "motion", "style", "glass", "density", "term", "face", "frame", "screen"}
    finally:
        app.dependency_overrides.clear()


def test_each_style_takes_its_own_status_bar_colour():
    app.dependency_overrides[current_viewer] = signed_in(Viewer(1, "Ann", False, "p1"))
    try:
        for style, light, dark in (("clean", "#F2F2F7", "#0B0B0D"), ("larp", "#EEF1F4", "#06080B"),
                                   ("glass", "#ECEEF2", "#0B0B0D")):
            client = TestClient(app)
            client.cookies.set("tb-style", style)
            assert f'<meta name="theme-color" content="{dark}">' in client.get("/install").text, style
            client.cookies.set("tb-theme", "light")
            assert f'<meta name="theme-color" content="{light}">' in client.get("/install").text, style
        css = Path("static/app.css").read_text(encoding="utf-8")
        js = Path("static/app.js").read_text(encoding="utf-8")
        for style, (light, dark) in main.BAR_COLOURS.items():
            assert f'{style}: ["{light}", "{dark}"]' in js, style  # app.js keeps the bar in step as you tap
        assert '--bg: #ECEEF2;' in css and '--bg: #0B0B0D;' in css and '--bg: #EEF1F4;' in css
    finally:
        app.dependency_overrides.clear()
