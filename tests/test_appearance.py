"""Appearance (theme and motion, kept on the device) and the speculation rules that fetch
the tabs before they are tapped. No database: the sign-in guard is stood in for."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import warnings
from types import SimpleNamespace

from fastapi.responses import HTMLResponse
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
    default = {"theme": "dark", "accent": "blue", "text": "standard", "motion": "system"}
    assert appearance_of(SimpleNamespace(cookies={})) == default
    chosen = {"tb-theme": "black", "tb-accent": "violet", "tb-text": "larger", "tb-motion": "reduced"}
    assert appearance_of(SimpleNamespace(cookies=chosen)) == {
        "theme": "black", "accent": "violet", "text": "larger", "motion": "reduced"}
    assert appearance_of(SimpleNamespace(cookies={"tb-theme": "system"}))["theme"] == "system"
    for bad in ('light" onload="x', "Light", "", "dark ", "<script>", "red"):
        cookies = {name: bad for name in ("tb-theme", "tb-accent", "tb-text", "tb-motion")}
        assert appearance_of(SimpleNamespace(cookies=cookies)) == default, bad
    assert main.appearance_summary(default) == "Graphite, Blue"
    assert main.appearance_summary(dict(default, theme="black", text="large")) == "Pure black, Blue, Large text"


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
                                                    "motion": "fast"})
        assert refused.status_code == 303 and refused.headers.get_list("set-cookie") == []
    finally:
        app.dependency_overrides.pop(current_viewer, None)


def test_saving_needs_a_sign_in():
    away = TestClient(app, follow_redirects=False).post("/appearance", data={"theme": "light"})
    assert away.status_code == 303 and away.headers["location"].startswith("/login")


def test_speculation_rules_fetch_only_the_tabs():
    client = TestClient(app)
    rules = client.get("/speculation-rules.json")
    assert rules.status_code == 200
    assert rules.headers["content-type"] == "application/speculationrules+json"
    body = json.loads(rules.text)
    assert set(body) == {"prefetch", "prerender"}
    for kind in body.values():
        (rule,) = kind
        assert rule["source"] == "document"
        # Only the tab bar, the scoreboard's page link and the rows of Settings, never the page you are on.
        assert rule["where"] == {"and": [{"selector_matches": ".subnav a, a.page-link, a.list-row"},
                                         {"not": {"selector_matches": "[aria-current]"}}]}
    assert body["prefetch"][0]["eagerness"] == "eager" and body["prerender"][0]["eagerness"] == "moderate"


def _headers_for(context: dict, status_code: int = 200) -> dict:
    """render() then the header middleware, around a stand-in template."""
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})
    original = main.templates.TemplateResponse
    main.templates.TemplateResponse = lambda *args, **kwargs: HTMLResponse("<p>page</p>", status_code=status_code)
    try:
        async def call_next(_request):
            return main.render(request, "index.html", dict(context), status_code=status_code)
        response = asyncio.run(main.response_headers(request, call_next))
    finally:
        main.templates.TemplateResponse = original
    return response.headers


def test_pages_point_to_the_rules_except_those_that_reload_themselves():
    assert _headers_for({})["speculation-rules"] == '"/speculation-rules.json"'
    assert "speculation-rules" not in _headers_for({"refresh": 3})   # the reading page, every 3 seconds
    assert "speculation-rules" not in _headers_for({}, status_code=404)
    assert _headers_for({"refresh": None})["speculation-rules"]      # a page that has stopped reloading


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
