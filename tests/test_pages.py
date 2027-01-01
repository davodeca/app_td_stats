"""Page details that need no database: wording helpers, error pages, phone-specific markup.

Every page in every state is rendered and parsed by scripts/check_pages.py, which
needs PostgreSQL and runs in CI. These are the parts that can be checked anywhere.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

with warnings.catch_warnings():  # starlette's notice about its httpx-based client; not ours to fix
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from fastapi import Request

from app import main, present
from app.auth import Viewer
from app.main import app
from app.services import Cell, ConfirmRow, ConfirmView

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "app.css").read_text(encoding="utf-8")
FILM_CSS = (ROOT / "static" / "film.css").read_text(encoding="utf-8")  # the films' own stage
JS = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
TEMPLATES = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / "templates").glob("*.html")}


def test_streak_reads_like_a_scoreboard():
    assert present.streak([]) == "—"
    assert present.streak([None, None]) == "—"
    assert present.streak(["won", "lost", "won", None, "won"]) == "W2"  # a week without a result is skipped
    assert present.streak(["won", "lost", "lost"]) == "L2"
    assert present.streak(["lost", "draw"]) == "D1"


def test_words_names_and_plurals():
    assert present.word("buy") == "Buy"
    assert present.word("stop limit") == "Stop Limit"
    assert present.word(None) == "—"
    people = [SimpleNamespace(name=n) for n in ("Ann", "Bo", "Cy")]
    assert present.names(people[:1]) == "Ann"
    assert present.names(people[:2]) == "Ann and Bo"
    assert present.names(people) == "Ann, Bo and Cy"
    assert present.plural(1, "trade") == "1 trade"
    assert present.plural(0, "trade") == "0 trades"
    assert present.plural(2, "duplicate row") == "2 duplicate rows"


def test_recorded_times_are_shown_in_the_battle_timezone():
    moment = datetime(2026, 11, 17, 23, 26, tzinfo=timezone.utc)
    assert present.local_stamp(moment, ZoneInfo("Europe/Sofia")) == "Wed Nov 18, 01:26 EET"
    assert present.local_stamp(moment, ZoneInfo("UTC")) == "Tue Nov 17, 23:26 UTC"
    assert present.local_stamp(moment.replace(tzinfo=None), ZoneInfo("UTC")) == "Tue Nov 17, 23:26 UTC"
    assert present.local_stamp(None, ZoneInfo("UTC")) == "—"


def test_the_daily_reset_is_given_on_the_battle_clock(monkeypatch):
    from app import services

    evening = datetime(2026, 11, 17, 20, 0, tzinfo=timezone.utc)  # Nov 17, 12:00 in Los Angeles
    monkeypatch.setattr(services, "app_tz", lambda: ZoneInfo("Europe/Sofia"))
    assert services.quota_reset(evening) == "10:00 EET (midnight Pacific time)"
    summer = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    assert services.quota_reset(summer) == "10:00 EEST (midnight Pacific time)"
    monkeypatch.setattr(services, "app_tz", lambda: ZoneInfo("America/Los_Angeles"))
    assert services.quota_reset(evening) == "midnight Pacific time"


def test_countdown_shows_two_units_at_most():
    close = datetime(2026, 11, 23, tzinfo=timezone.utc)
    assert present.countdown(close, close - timedelta(days=4, hours=2, minutes=17)) == "4d 02h"
    assert present.countdown(close, close - timedelta(hours=5, minutes=3)) == "5h 03m"
    assert present.countdown(close, close - timedelta(minutes=7)) == "07m"
    assert present.countdown(close, close + timedelta(seconds=1)) == "closed"
    # static/app.js ticks the same format (tests/js/app_behaviour.js runs it)
    assert 'days + "d " + pad(hours) + "h"' in JS and 'hours + "h " + mins' in JS


def test_every_phone_reads_hours_minutes_and_left():
    """The clock says what it is at every width: "5h 33m left". A bare "6h 01m" left the user
    asking what it was, and "5h left" was too rough (2026-12-13). On a narrow phone the battle's
    name gives way first, then the names in the record, so the row never runs off the screen."""
    import jinja2

    clock = next(l for l in TEMPLATES["base.html"].splitlines() if 'class="tb-clock"' in l)
    def render(countdown):
        return jinja2.Environment(autoescape=True).from_string(clock).render(
            shell={"countdown": countdown, "close_iso": "2026-12-14T00:00:00+02:00"})
    assert '>5h 33m</span><span class="tb-left"> left</span>' in render("5h 33m")
    assert '>closed</span><span class="tb-left" hidden> left</span>' in render("closed")
    assert not re.search(r"\.tb-(left|count)[^{]*\{[^}]*display: none", CSS)
    phone = CSS.split("@media (max-width: 760px) {", 1)[1].split("\n}", 1)[0]
    assert ".topbar-inner { grid-template-columns: minmax(0, 1fr) minmax(0, auto) auto;" in phone
    assert re.search(r"\.tb-record \{[^}]*min-width: 0;", phone)
    assert re.search(r"\.tb-name \{[^}]*overflow: hidden;[^}]*text-overflow: ellipsis;", CSS)
    # it ticks over the moment a minute runs out (tests/js/app_behaviour.js runs the clock)
    assert "window.setTimeout(loop, (close - Date.now()) % 60000 + 250)" in JS


def _view(*cells: Cell, deleted: bool = False, equity: Cell | None = None) -> ConfirmView:
    rows = [ConfirmRow("r0", list(cells), deleted=deleted)]
    equity = equity or Cell("end_equity", "end_equity", "100244.00")
    return ConfirmView(["qty", "fill_price"], rows, equity, "verified", sum(c.flagged for c in cells), 0)


def test_confirm_page_counts_what_is_left_to_confirm():
    clean = Cell("r0.qty", "qty", "100")
    unsure = Cell("r0.fill_price", "fill_price", "415.25", flagged=True)
    done = Cell("r0.fill_price", "fill_price", "415.25", flagged=True, ok=True)
    assert _view(clean).flag_summary == "every cell read cleanly"
    assert _view(clean, unsure).flag_summary == "1 of 1 flagged cell to confirm"
    assert _view(clean, done).flag_summary == "all 1 flagged cell confirmed"
    assert _view(clean, unsure, deleted=True).flag_summary == "every cell read cleanly"  # a deleted row asks nothing
    differs = Cell("end_equity", "end_equity", "100300.00", flagged=True)
    assert _view(unsure, equity=differs).flag_summary == "2 of 2 flagged cells to confirm"
    # static/app.js rewrites the same sentence as boxes are ticked
    for fragment in ('"every cell read cleanly"', '" flagged "', '" to confirm"', '" confirmed"'):
        assert fragment in JS


def test_error_pages_explain_instead_of_echoing_the_framework():
    client = TestClient(app)
    missing = client.get("/no-such-page")
    assert missing.status_code == 404 and "There is no page at this address." in missing.text
    assert "Not Found" not in missing.text
    wrong = client.post("/history")
    assert wrong.status_code == 405 and "only takes form submissions" in wrong.text
    from app.main import current_viewer, get_db

    app.dependency_overrides[get_db] = lambda: None  # these routes open a session first; no database here
    app.dependency_overrides[current_viewer] = signed_in_as(Viewer(1, "Ann", True, "p1"))
    try:
        for path in ("/submit/abc/confirm", "/capture/abc"):  # a mistyped id: a page, never FastAPI's JSON
            typo = client.get(path)
            assert typo.status_code == 404 and "There is no page at this address." in typo.text, path
            assert typo.headers["content-type"].startswith("text/html")
        cut_off = client.post("/submit/1/confirm", content=b"\xff\xfe",  # an upload the connection cut short
                              headers={"content-type": "multipart/form-data; boundary=x"})
        assert cut_off.status_code == 400 and "did not arrive complete" in cut_off.text
        assert cut_off.headers["content-type"].startswith("text/html")
        for path, target in (
            ("/status/model-test", "/status"),
            ("/week/2026-11-16/review", "/week/2026-11-16#review"),
            ("/submit/5/read", "/submit/5/confirm"),
        ):
            response = client.get(path, follow_redirects=False)
            assert response.status_code == 303 and response.headers["location"] == target, path
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(current_viewer, None)
    # a home-screen app has no reload button, so the "database is waking up" page carries one
    assert "{% if retry %}<a class=\"link\" href=\"\">Try again</a>" in TEMPLATES["error.html"]


def signed_in_as(viewer: Viewer):
    """Stand-in for the sign-in guard: this viewer, without a database."""
    def guard(request: Request) -> Viewer:
        request.state.viewer = viewer
        return viewer
    return guard


def test_every_page_needs_a_sign_in():
    client = TestClient(app)
    for path, target in (
        ("/", "/login"),
        ("/history?x=1", "/login?next=%2Fhistory%3Fx%3D1"),  # back to the same page afterwards
        ("/status/model-test", "/login?next=%2Fstatus%2Fmodel-test"),
        ("/submit/5/confirm", "/login?next=%2Fsubmit%2F5%2Fconfirm"),
    ):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == target, path
    posted = client.post("/submit", follow_redirects=False)
    assert posted.status_code == 303 and posted.headers["location"] == "/login"
    # a cookie that no longer signs anyone in is dropped on the way (no database: nobody is found)
    stale = TestClient(app, cookies={"tb_session": "x"}).get("/", follow_redirects=False)
    assert stale.status_code in (303, 503)
    # what a phone needs before it can sign in
    for path in ("/healthz", "/manifest.json", "/sw.js", "/favicon.ico", "/apple-touch-icon.png", "/static/app.css"):
        assert client.get(path).status_code == 200, path
    login = client.get("/login")
    assert login.status_code == 200 and 'name="passcode"' in login.text and 'action="/login"' in login.text
    assert 'class="subnav"' not in login.text  # no tabs until signed in
    base = TEMPLATES["base.html"]
    assert "{% set tabs = tabs + [('settings', '/settings', 'You'" in base  # the last tab, for everyone


def test_settings_holds_everything_that_is_not_a_week():
    """One place for each thing: the tabs are the game, You is the person and the rest, and every
    page under You leads back to it. No links hidden in a footer."""
    base, settings = TEMPLATES["base.html"], TEMPLATES["settings.html"]
    assert "signed-in" not in base and "<footer" not in base
    assert '<form class="list-group" method="post" action="/logout">' in settings and "Signed in on this device" in settings
    for href in ("/profile", "/history", "/appearance", "/widget", "/install", "/keys", "/feedback"):
        assert f"row('{href}'" in settings, href
    admin_part = settings.split("{% if shell and (me.is_admin or as_player(request)) %}\n<section", 1)[1].split("</section>", 1)[0]
    assert "row('/admin'" in admin_part and admin_part.count("row(") == 1  # the rest is on Admin, the admin's own tab
    assert "{{ modes('/settings') }}" in admin_part  # the way back from Player mode, and to a hidden tab
    assert "{% if me.is_admin and ways.tab %}{% set tabs = tabs + [('admin', '/admin', 'Admin'" in base
    for name in ("appearance", "widget", "install", "keys", "feedback"):
        assert "{% set nav = 'settings' %}{% set back = ('/settings', 'You') %}" in TEMPLATES[f"{name}.html"], name
    assert "{% if not shell.ctx.rules.admin.tab %}{% set back = ('/settings', 'You') %}{% endif %}" in TEMPLATES["admin.html"]
    for name in ("admin_weeks", "admin_market", "admin_intro", "admin_record", "status"):
        assert "{% set nav = 'admin' %}{% set back = ('/admin', 'Admin') %}" in TEMPLATES[f"{name}.html"], name
    for href in ("/admin/players", "/admin/players#feedback", "/admin/weeks", "/admin/market", "/admin/intro", "/admin/record", "/status", "/days"):
        assert f"tile('{href}'" in TEMPLATES["admin.html"], href
    assert '{% if back and me %}<a class="back-link" href="{{ back[0] }}">' in base


def test_pages_are_built_for_a_phone():
    base = TEMPLATES["base.html"]
    assert '<meta name="color-scheme" content="dark">' in base
    assert 'name="format-detection" content="telephone=no' in base  # order IDs are not phone numbers
    root = re.search(r":root\s*\{(.*?)\}", CSS, re.S).group(1)
    assert "color-scheme: dark;" in root
    # iOS zooms into any text box under 16px
    assert re.search(r"@media \(max-width: 760px\), \(pointer: coarse\) \{\s*input, select, textarea, \.cell-input "
                     r"\{ font-size: max\(16px, 1rem\); \}", CSS)
    coarse = CSS.split("@media (pointer: coarse) {", 1)[1].split("\n}", 1)[0]
    assert "min-height: 44px" in coarse and ".subnav a" in coarse
    assert "-webkit-appearance: none;" in CSS
    # the sticky top bar must not cover a heading reached through #review or #model-test
    assert "scroll-padding-top: calc(var(--bar-h) + var(--nav-h) + env(safe-area-inset-top)" in CSS
    # hover looks only for a real, precise pointer: a tapped control would keep one, and some
    # Android phones report hover for a finger
    assert ":hover" not in re.sub(r"@media \(hover: hover\) and \(pointer: fine\) \{.*?\n\}", "", CSS, flags=re.S)
    # taps fire at once, and a sideways swipe in a table does not become "go back"
    assert "touch-action: manipulation" in CSS and "overscroll-behavior-x: contain" in CSS
    assert "interactive-widget=resizes-content" in base
    assert 'addEventListener("touchstart"' in JS  # iOS needs it before :active applies
    # on a phone the trade table shows Symbol to P&L before it scrolls sideways, and the standings fit
    heads = re.findall(r'<th scope="col"[^>]*>([^<]+)</th>', TEMPLATES["week.html"])
    assert heads[:5] == ["Symbol", "Side", "Qty", "Fill", "P&amp;L"]
    phone = CSS.split("@media (max-width: 760px) {", 1)[1].split("\n}", 1)[0]
    assert ".table th { white-space: normal;" in phone and "padding-left: 8px" in phone
    assert "@media (max-width: 480px) {\n  .col-dates { display: none; }" in CSS
    # the iPhone decimal keypad has no minus key: P&L, often negative, must get the full keyboard
    confirm = TEMPLATES["confirm.html"]
    keypad = re.search(r"\{% set keypad_fields = \(([^)]*)\) %\}", confirm).group(1)
    assert "'qty'" in keypad and "'fill_price'" in keypad and "'pnl'" not in keypad
    assert all("keypad_fields" in line for line in confirm.splitlines() if 'inputmode="decimal"' in line and "{%" in line)
    # selects lose their native arrow in the reset, so every one must sit in the wrapper that draws one
    for name, html in TEMPLATES.items():
        assert html.count("<select") == html.count('<span class="select"><select'), name
    # a home-screen app has no reload button: scoreboards refetch on return, forms never do
    live = {name for name, html in TEMPLATES.items() if "{% block body_attrs %} data-live{% endblock %}" in html}
    assert live == {"index.html", "week.html", "history.html", "breakdown.html", "challenges.html"}
    assert "{% block body_attrs %}{% endblock %}" in base and "function freshOnReturn()" in JS


def test_every_class_in_the_templates_is_styled():
    styled = set(re.findall(r"\.([A-Za-z][\w-]*)", re.sub(r"/\*.*?\*/", "", CSS + FILM_CSS, flags=re.S)))
    unstyled_on_purpose = {"tb-count"}  # inherits everything from .tb-week
    used = set()
    for html in TEMPLATES.values():
        for value in re.findall(r'class="([^"]*)"', html):
            value = re.sub(r"\{\{.*?\}\}", "{}", re.sub(r"\{%.*?%\}", " ", value))
            used.update(token for token in value.split() if "{" not in token and not token.endswith("-"))
    assert used - styled - unstyled_on_purpose == set()


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_scoreboards_reload_on_return_and_never_cut_a_form_short():
    """app.js against stub browser objects: when a page reloads itself, and that
    the whole script starts on a page with none of its elements."""
    done = subprocess.run(
        ["node", str(ROOT / "tests" / "js" / "app_behaviour.js"), str(ROOT / "static" / "app.js")],
        capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0 and "FAIL" not in done.stdout, done.stdout + done.stderr
    assert done.stdout.count("ok ") == 13


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_return_figures_count_only_when_there_is_news():
    """app.js against stub browser objects: a figure counts up the first time, stands still
    when unchanged, counts from the old value when changed, and respects less motion."""
    done = subprocess.run(
        ["node", str(ROOT / "tests" / "js" / "countup.js"), str(ROOT / "static" / "app.js")],
        capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0 and "FAIL" not in done.stdout, done.stdout + done.stderr
    assert done.stdout.count("ok ") == 5


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_page_swaps_never_fly_and_a_tap_answers_at_once():
    """app.js against stub browser objects: less motion skips the swap, a scrolled page drops
    the names that would fly across the screen, and a tap on a link starts the top bar."""
    done = subprocess.run(
        ["node", str(ROOT / "tests" / "js" / "page_swap.js"), str(ROOT / "static" / "app.js")],
        capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0 and "FAIL" not in done.stdout, done.stdout + done.stderr
    assert done.stdout.count("ok ") == 6


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_pages_change_in_place_and_anything_unusual_loads_the_ordinary_way():
    """app.js against stub browser objects: a tap swaps the next page into this one, a press
    starts the fetch early, recent pages come from memory, and a page that reloads itself, a
    new version, a non-page answer or no connection is an ordinary page load instead."""
    done = subprocess.run(
        ["node", str(ROOT / "tests" / "js" / "soft_nav.js"), str(ROOT / "static" / "app.js")],
        capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0 and "FAIL" not in done.stdout, done.stdout + done.stderr
    assert done.stdout.count("ok ") == 20


def test_the_breakdown_keeps_what_a_person_unfolded():
    parts = lambda value: main.report_parts(SimpleNamespace(cookies={"tb-report": value} if value is not None else {}))
    assert parts(None) == [] and parts("") == []  # a first visit shows the key figures only
    assert parts("split.notes") == ["notes", "split"]
    assert parts('notes" onload="x.keywords.nothing') == ["keywords"]  # only known words reach the page
    page = Path("templates/breakdown.html").read_text(encoding="utf-8")
    used = set(re.findall(r"(?:part|tick)\('([a-z]+)'", page))
    assert used == set(main.REPORT_PARTS)  # every part on the page can be remembered, and none is left over
