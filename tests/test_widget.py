"""The home-screen widget: its read-only key, GET /widget.json and the Widget page.

No PostgreSQL and no network: the key's storage runs on an in-memory SQLite database
with only the tables it touches, and the routes run with the database stubbed out.
"""
from __future__ import annotations

import html
import json
import logging
import re
import shutil
import subprocess
import warnings
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

with warnings.catch_warnings():  # starlette's notice about its httpx-based client; not ours to fix
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from fastapi import Request

from app import auth, main, scoring, services, widget
from app.auth import Viewer
from app.db import Base
from app.models import Battle, Participant, Player, SignIn, WidgetKey

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "app.css").read_text(encoding="utf-8")
SOFIA = ZoneInfo("Europe/Sofia")
MONDAY = date(2026, 12, 7)


# ---------------------------------------------------------------------------
# The key, stored
# ---------------------------------------------------------------------------

@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    tables = [Base.metadata.tables[name] for name in ("players", "battles", "participants", "sign_ins", "widget_keys")]
    Base.metadata.create_all(engine, tables=tables)
    with Session(engine) as session:
        battle = Battle(name="Friends")
        ann = Player(name="Ann", accent_color="p1", start_equity=Decimal("100000"), is_admin=True)
        sam = Player(name="Sam", accent_color="p2", start_equity=Decimal("100000"))
        session.add_all([battle, ann, sam])
        session.flush()
        session.add_all([Participant(battle_id=battle.id, player_id=ann.id),
                         Participant(battle_id=battle.id, player_id=sam.id)])
        session.commit()
        yield session


def sam_of(db: Session) -> Player:
    return db.scalar(select(Player).where(Player.name == "Sam"))


def test_a_key_is_shown_once_and_only_its_hash_is_kept(db):
    sam = sam_of(db)
    key = widget.create(db, sam.id)
    assert key.startswith("tbw_") and len(key) > 40
    row = db.scalar(select(WidgetKey))
    assert row.token_hash == auth.token_hash(key) and key not in row.token_hash
    assert widget.player_for(db, key, MONDAY).id == sam.id
    assert widget.player_for(db, key + "x", MONDAY) is None
    assert widget.player_for(db, "tbw_" + "a" * 43, MONDAY) is None
    assert widget.player_for(db, auth.token_hash(key), MONDAY) is None  # the stored hash opens nothing


def test_a_new_key_replaces_the_old_and_removing_it_closes_the_widget(db):
    sam = sam_of(db)
    first = widget.create(db, sam.id)
    second = widget.create(db, sam.id)
    assert db.scalar(select(func.count()).select_from(WidgetKey)) == 1
    assert widget.player_for(db, first, MONDAY) is None
    assert widget.player_for(db, second, MONDAY).id == sam.id
    assert widget.revoke(db, sam.id) is True
    assert widget.player_for(db, second, MONDAY) is None
    assert widget.revoke(db, sam.id) is False


def test_a_player_who_left_or_got_a_new_passcode_loses_the_widget(db):
    sam = sam_of(db)
    key = widget.create(db, sam.id)
    span = db.scalar(select(Participant).where(Participant.player_id == sam.id))
    span.left_on = MONDAY
    db.commit()
    assert widget.player_for(db, key, MONDAY) is None  # out of the battle this week
    assert widget.player_for(db, key, MONDAY - timedelta(days=7)).id == sam.id  # still in, the week before
    auth.set_passcode(db, sam, "amber-otter-42")
    db.commit()
    assert db.scalar(select(func.count()).select_from(WidgetKey)) == 0
    assert widget.current(db, sam.id) is None


def test_last_read_is_written_at_most_once_an_hour(db):
    sam = sam_of(db)
    key = widget.create(db, sam.id)
    start = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
    widget.player_for(db, key, MONDAY, now=start)
    widget.player_for(db, key, MONDAY, now=start + timedelta(minutes=30))
    assert widget.current(db, sam.id).last_used_at.replace(tzinfo=timezone.utc) == start
    widget.player_for(db, key, MONDAY, now=start + timedelta(minutes=61))
    assert widget.current(db, sam.id).last_used_at.replace(tzinfo=timezone.utc) == start + timedelta(minutes=61)


def test_the_key_is_read_from_a_bearer_header_only():
    key = "tbw_" + "k" * 43
    assert widget.bearer(f"Bearer {key}") == key
    assert widget.bearer(f"bearer   {key}  ") == key
    assert widget.bearer(key) == ""
    assert widget.bearer(f"Basic {key}") == ""
    assert widget.bearer("Bearer maple-river-42") == ""  # a passcode is not a widget key
    assert widget.bearer("Bearer tbw_" + "k" * 200) == ""


# ---------------------------------------------------------------------------
# What the widget reads
# ---------------------------------------------------------------------------

def week_of(*, closed=False, accepts=True):
    """This week between Ann (confirmed, +1.234%), Sam (waiting) and Cy (uploaded, not confirmed)."""
    ann = SimpleNamespace(id=1, name="Ann", accent_color="p1")
    sam = SimpleNamespace(id=2, name="Sam & Co", accent_color="p2")
    cy = SimpleNamespace(id=3, name="Cy", accent_color="nonsense")
    week = SimpleNamespace(id=9, week_start=MONDAY, week_end=MONDAY + timedelta(days=6))

    def entry(player, ret, *, confirmed=False, draft=None, winner=False):
        return SimpleNamespace(player=player, submission=SimpleNamespace() if confirmed else None, draft_id=draft,
                               ret=scoring.WeekReturn(Decimal("100000"), None, ret), is_winner=winner)

    players = [entry(ann, Decimal("1.2345"), confirmed=True, winner=True), entry(sam, None), entry(cy, None, draft=7)]
    detail = SimpleNamespace(week=week, number=14, players=players, decided=False, winner=ann,
                             margin=Decimal("1.2345"), is_current=True, is_closed=closed, market=None, accepts_submissions=accepts,
                             missing=[sam, cy], void="", named="")
    rules = SimpleNamespace(has=lambda part, player_id=None: part != "desk", app={"closed": False})  # the desk's part is tested in tests/test_desk.py
    base = {"ctx": SimpleNamespace(season=SimpleNamespace(name="Winter"), current=week, rules=rules), "data": None,
            "record": [(ann, 3), (sam, 1), (cy, 0)]}
    return base, detail


def test_the_widget_gets_the_scoreboard_in_plain_json(monkeypatch):
    monkeypatch.setattr(services, "app_tz", lambda: SOFIA)
    base, detail = week_of()
    now = datetime(2026, 12, 13, 4, 30, tzinfo=timezone.utc)  # 06:30 Sunday in Sofia
    body = widget.payload(base, detail, viewer_id=2, status="Ann leads by 1.23 percentage points", now=now)
    assert body["week"] == {"number": 14, "start": "2026-12-07", "end": "2026-12-13",
                            "closes_at": "2026-12-14T00:00:00+02:00", "closed": False, "market": None, "left": "17h 30m"}
    ann, sam, cy = body["players"]
    assert ann == {"name": "Ann", "color": "p1", "hex": "#E6BB76", "state": "confirmed", "return_pct": 1.23,
                   "return_text": "+1.23%", "sign": "pos", "leading": True, "weeks_won": 3, "you": False}
    assert (sam["state"], sam["return_text"], sam["return_pct"], sam["sign"], sam["you"]) == (
        "waiting", "No return yet", None, "none", True)
    assert (cy["state"], cy["return_text"], cy["color"]) == ("uploaded", "Not confirmed", "p1")  # unknown colour: p1
    assert body["status"] == "Ann leads by 1.23 percentage points"
    assert body["updated_at"] == "2026-12-13T04:30:00+00:00" and body["season"] == "Winter"
    # nothing to act on and no amounts of money
    flat = repr(body)
    assert "100000" not in flat and "equity" not in flat and "/submit" not in flat
    _, closed = week_of(closed=True, accepts=False)
    after = widget.payload(base, closed, 2, "", now)
    assert after["players"][1]["return_text"] == "No result" and after["week"]["closed"] is True


def test_widget_colours_are_the_stylesheets_player_colours():
    root = re.search(r":root\s*\{(.*?)\}", CSS, re.S).group(1)
    for token, hex_value in widget.PLAYER_HEX.items():
        assert re.search(rf"--{token}:\s*{hex_value}\b", root), token


def test_the_android_widget_reads_only_fields_the_server_sends(monkeypatch):
    """android/.../WidgetStore.kt parses /widget.json: every field it reads must be in the payload."""
    source = ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "tradebattle" / "app" / "WidgetStore.kt"
    if not source.exists():
        pytest.skip("no Android project")
    kotlin = source.read_text(encoding="utf-8")
    parser = kotlin.split("fun parseBoard", 1)[1].split("fun parseDesk", 1)[0].split("\n}\n", 1)[0]  # not the app's own stored settings; the desk part: test_desk.py
    read = set(re.findall(r'\.(?:get|opt)(?:String|Int|Boolean|JSONObject|JSONArray)\("(\w+)"', parser))
    assert {"week", "players", "number", "closes_at", "hex", "return_text", "sign", "leading", "status"} <= read
    monkeypatch.setattr(services, "app_tz", lambda: SOFIA)
    base, detail = week_of()
    body = widget.payload(base, detail, 2, "", datetime(2026, 12, 13, 4, 30, tzinfo=timezone.utc))
    sent = set(body) | set(body["week"]) | set(body["players"][0])
    assert read - {"desk"} <= sent, read - sent  # left out when the admin switched the Desk off
    # the colours the widgets draw with are the stylesheet's (Palette.kt), on each theme they offer
    palette = (source.parent / "Palette.kt").read_text(encoding="utf-8")
    light = re.search(r':root\[data-theme="light"\]\s*\{(.*?)\}', CSS, re.S).group(1)
    black = re.search(r':root\[data-theme="black"\]\s*\{(.*?)\}', CSS, re.S).group(1)

    def hex_of(token, block=CSS):
        return re.search(rf"--{token}:\s*#([0-9A-F]{{6}})", block).group(1)

    for name, token in (("Surface", "surface"), ("Ink", "text"), ("Dim", "text-dim"), ("Gain", "pos"), ("Loss", "neg")):
        assert f"val Dark{name} = Color(0xFF{hex_of(token)})" in palette, name
        assert f"val Light{name} = Color(0xFF{hex_of(token, light)})" in palette, name
    assert f"val BlackSurface = Color(0xFF{hex_of('bg', black)})" in palette
    assert f"val BlackInk = Color(0xFF{hex_of('text', black)})" in palette
    # each player's colour, dark and light, by the token the payload sends
    dark_players, light_players = palette.split("DarkPlayers", 1)[1].split("LightPlayers", 1)
    for token in widget.PLAYER_HEX:
        assert f'"{token}" to Color(0xFF{hex_of(token)})' in dark_players, token
        assert f'"{token}" to Color(0xFF{hex_of(token, light)})' in light_players, token
    # the accents (fill, text on dark, text on light), as on the site's Appearance page
    blocks = {"blue": re.search(r":root\s*\{(.*?)\}", CSS, re.S).group(1)}
    blocks |= {m.group(1): m.group(2) for m in re.finditer(r':root\[data-accent="(\w+)"\]\s*\{(.*?)\}', CSS)}
    assert set(blocks) == set(main.ACCENTS)
    for accent, block in blocks.items():
        fill, hi, lo = (hex_of(f"a-{part}", block) for part in ("fill", "hi", "lo"))
        assert f"{accent.upper()}(0xFF{fill}, 0xFF{hi}, 0xFF{lo})" in palette, accent


# ---------------------------------------------------------------------------
# GET /widget.json and /.well-known/assetlinks.json
# ---------------------------------------------------------------------------

GOOD = "tbw_" + "g" * 43


@pytest.fixture
def served(monkeypatch):
    """The routes with no database: GOOD belongs to Sam, anything else to nobody."""
    @contextmanager
    def no_database():
        yield SimpleNamespace()

    base, detail = week_of()
    sam = SimpleNamespace(id=2, name="Sam & Co", is_admin=False)
    monkeypatch.setattr(main, "new_session", no_database)
    monkeypatch.setattr(services, "app_tz", lambda: SOFIA)
    monkeypatch.setattr(main.services, "today", lambda: date(2026, 12, 13))
    monkeypatch.setattr(main.widget, "player_for", lambda db, token, monday: sam if token == GOOD else None)
    monkeypatch.setattr(main, "shell", lambda db: {**base, "vote": None})
    monkeypatch.setattr(main.services, "week_detail", lambda db, data, week: detail)
    monkeypatch.setattr(main.widget, "throttle", auth.Throttle(limit=3, window=60))
    return TestClient(main.app)


def test_the_widget_reads_this_week_with_its_key_and_no_cookie(served):
    response = served.get("/widget.json", headers={"Authorization": f"Bearer {GOOD}"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store"
    assert "set-cookie" not in response.headers
    body = response.json()
    assert [p["name"] for p in body["players"]] == ["Ann", "Sam & Co", "Cy"]
    assert body["players"][1]["you"] is True
    assert body["status"] == "Ann leads by 1.23 percentage points"  # the scoreboard's own sentence, unescaped


def test_no_key_a_wrong_key_or_a_key_in_the_address_is_refused(served, caplog):
    assert served.get("/widget.json").status_code == 401
    assert served.get(f"/widget.json?key={GOOD}").status_code == 401  # addresses end up in logs
    served.cookies.set("tb_session", "x")
    assert served.get("/widget.json").status_code == 401  # the sign-in cookie opens nothing here
    served.cookies.clear()
    with caplog.at_level(logging.INFO, logger="tradebattle.activity"):
        wrong = served.get("/widget.json", headers={"Authorization": "Bearer tbw_" + "w" * 43})
    assert wrong.status_code == 401 and wrong.headers["www-authenticate"] == "Bearer"
    assert "Widget page" in wrong.json()["error"]
    lines = [r.getMessage() for r in caplog.records if r.name == "tradebattle.activity"]
    assert lines == ['widget-key-refused from="testclient"']  # who tried, never the key


def test_wrong_keys_lead_to_a_wait(served):
    for _ in range(3):
        served.get("/widget.json", headers={"Authorization": "Bearer tbw_" + "w" * 43})
    blocked = served.get("/widget.json", headers={"Authorization": f"Bearer {GOOD}"})
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0


def test_a_sleeping_database_gets_a_json_answer(served, monkeypatch):
    from sqlalchemy.exc import OperationalError

    @contextmanager
    def asleep():
        raise OperationalError("SELECT 1", {}, Exception("server closed the connection"))
        yield  # pragma: no cover

    monkeypatch.setattr(main, "new_session", asleep)
    response = served.get("/widget.json", headers={"Authorization": f"Bearer {GOOD}"})
    assert response.status_code == 503 and "tries again later" in response.json()["error"]


def test_the_android_app_is_vouched_for_without_signing_in():
    response = TestClient(main.app).get("/.well-known/assetlinks.json")
    assert response.status_code == 200 and response.headers["content-type"] == "application/json"
    [statement] = response.json()
    assert statement["relation"] == ["delegate_permission/common.handle_all_urls"]
    assert statement["target"]["package_name"] == "com.tradebattle.app"
    [fingerprint] = statement["target"]["sha256_cert_fingerprints"]
    assert re.fullmatch(r"(?:[0-9A-F]{2}:){31}[0-9A-F]{2}", fingerprint)
    android = (ROOT / "android" / "app" / "build.gradle.kts")
    if android.exists():  # the app's package is the one the site vouches for
        assert 'applicationId = "com.tradebattle.app"' in android.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The Widget page
# ---------------------------------------------------------------------------

def signed_in(viewer: Viewer):
    def guard(request: Request) -> Viewer:
        request.state.viewer = viewer
        return viewer
    return guard


@pytest.fixture
def page(monkeypatch):
    made = []
    state = {"key": None}

    def create(db, player_id):
        made.append(player_id)
        state["key"] = SimpleNamespace(created_at=datetime(2026, 12, 13, 4, 0, tzinfo=timezone.utc), last_used_at=None)
        return "tbw_new-key-shown-once"

    def revoke(db, player_id):
        had, state["key"] = state["key"] is not None, None
        return had

    monkeypatch.setattr(main, "shell", lambda db: None)
    monkeypatch.setattr(main.widget, "current", lambda db, player_id: state["key"])
    monkeypatch.setattr(main.widget, "create", create)
    monkeypatch.setattr(main.widget, "revoke", revoke)
    main.app.dependency_overrides[main.get_db] = lambda: None
    main.app.dependency_overrides[main.current_viewer] = signed_in(Viewer(2, "Sam", False, "p2"))
    try:
        yield TestClient(main.app), made
    finally:
        main.app.dependency_overrides.pop(main.get_db, None)
        main.app.dependency_overrides.pop(main.current_viewer, None)


def test_the_widget_page_makes_shows_once_and_removes_a_key(page):
    client, made = page
    empty = client.get("/widget")
    assert empty.status_code == 200 and "Make a widget key" in empty.text and "tbw_" not in empty.text
    # Reachable from its row in Settings, and it leads back there
    assert "row('/widget'" in (ROOT / "templates" / "settings.html").read_text(encoding="utf-8")
    assert 'href="/settings"' in empty.text
    shown = client.post("/widget/key", follow_redirects=False)
    assert shown.status_code == 200 and made == [2]
    assert 'value="tbw_new-key-shown-once" readonly' in shown.text  # in the page, never in an address
    assert shown.headers["cache-control"] == "no-store"
    assert "shown only this once" in shown.text and "Make a new key" in shown.text
    again = client.get("/widget")
    assert "tbw_new-key-shown-once" not in again.text and "not used yet" in again.text
    removed = client.post("/widget/key/remove", follow_redirects=False)
    assert removed.status_code == 303 and removed.headers["location"] == "/widget?removed=1"
    assert "Your widget key is removed" in client.get("/widget?removed=1").text
    assert client.get("/widget/key", follow_redirects=False).headers["location"] == "/widget"


IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
ANDROID_PHONE = "Mozilla/5.0 (Linux; Android 15; SM-S921B) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile"
TOKEN = "tbw_" + "Ab9_-" * 8 + "xyz"  # what widget.new_token makes: 43 URL-safe characters after the prefix


def test_the_iphone_script_gets_this_site_and_the_key_and_nothing_else():
    script = widget.ios_script("https://tradebattle.example/", TOKEN)
    assert 'const SITE = "https://tradebattle.example/";' in script
    assert f'const KEY = "{TOKEN}";' in script
    assert "__TB_" not in script and script.count(TOKEN) == 1
    # Both are checked before they go in, so neither can end the string it sits in
    for site, token in (('https://x.example/";Safari.open("https://elsewhere");//', TOKEN),
                        ("javascript:alert(1)//", TOKEN), ("https://x.example", TOKEN),
                        ("https://x.example/", 'tbw_aaaaaaaaaaaaaaaaaaaaaaa";x="'), ("https://x.example/", "tbw_short")):
        with pytest.raises(ValueError):
            widget.ios_script(site, token)
    # The template's placeholders are each there once, as whole JSON strings
    source = widget.IOS_SCRIPT.read_text(encoding="utf-8")
    assert source.count('"__TB_SITE__"') == 1 and source.count('"__TB_KEY__"') == 1
    assert widget.on_iphone(IPHONE) and not widget.on_iphone(ANDROID_PHONE)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_the_iphone_widget_draws_every_case_against_scriptable_stand_ins():
    """app/ios_widget.js against stand-ins for the documented Scriptable API: the Bearer key,
    sizes, the live countdown, colours, a refused key, no signal, the lock screen, and the other
    designs and looks chosen in the widget's Parameter field."""
    done = subprocess.run(
        ["node", str(ROOT / "tests" / "js" / "ios_widget.js"), str(widget.IOS_SCRIPT)],
        capture_output=True, text=True, timeout=60, encoding="utf-8",
    )
    assert done.returncode == 0 and "FAIL" not in done.stdout, done.stdout + done.stderr
    assert done.stdout.count("ok ") == 53


def test_the_iphone_scripts_terminals_are_the_sites():
    source = widget.IOS_SCRIPT.read_text(encoding="utf-8")
    larp = re.search(r':root\[data-style="larp"\]\s*\{(.*?)\}', CSS, re.S).group(1)
    for term in ("slate", "amber", "green", "navy"):
        css = larp if term == "slate" else re.search(
            rf':root\[data-style="larp"\]\[data-term="{term}"\],.*?\{{(.*?)\}}', CSS, re.S).group(1)
        want = {"bg": "bg", "text": "text", "dim": "text-dim", "head": "info", "mark": "warn"}
        line = re.search(rf"  {term}: \{{(.*?)\}}", source).group(1)
        for name, token in want.items():
            colour = re.search(rf"--{token}:\s*(#[0-9A-F]{{6}})", css).group(1)
            assert f'{name}: "{colour}"' in line, (term, name)
    for name in ("pos", "neg"):
        assert f'{name}: "{re.search(rf"--{name}:{chr(92)}s*(#[0-9A-F]{{6}})", larp).group(1)}"' in source.split("TERMINAL_SIGNS", 1)[1].split("\n", 1)[0]


def test_the_widget_page_leads_with_the_phone_it_is_open_on(page):
    client, _ = page
    on_iphone = client.get("/widget", headers={"User-Agent": IPHONE}).text
    on_android = client.get("/widget", headers={"User-Agent": ANDROID_PHONE}).text
    assert on_iphone.index('id="iphone"') < on_iphone.index('id="android"')
    assert on_android.index('id="android"') < on_android.index('id="iphone"')
    assert 'class="btn btn-primary" type="submit">Make the iPhone widget' in on_iphone
    assert 'class="btn btn-primary" type="submit">Make a widget key' in on_android
    for text in (on_iphone, on_android):
        assert text.count("btn-primary") == 1  # one primary button
        assert 'href="https://apps.apple.com/app/scriptable/id1405459188"' in text
        assert "no iPhone widget" not in text


def test_the_iphone_widget_script_is_shown_once_with_its_key(page, monkeypatch, caplog):
    client, made = page
    monkeypatch.setattr(main.widget, "create", lambda db, player_id: made.append(player_id) or TOKEN)
    with caplog.at_level(logging.INFO, logger="tradebattle.activity"):
        shown = client.post("/widget/iphone", headers={"User-Agent": IPHONE}, follow_redirects=False)
    assert shown.status_code == 200 and made == [2]
    assert shown.headers["cache-control"] == "no-store"
    box = re.search(r'<textarea class="input mono script-box" id="ios-script"[^>]*>(.*?)</textarea>', shown.text, re.S)
    assert box, "the script is in the page"
    script = html.unescape(box.group(1))
    assert f'const KEY = "{TOKEN}";' in script and 'const SITE = "http://testserver/";' in script
    assert script == widget.ios_script("http://testserver/", TOKEN)
    assert 'data-copy="ios-script"' in shown.text and shown.text.count("btn-primary") == 1  # Copy is the one
    assert "shown only this once" in shown.text
    lines = [r.getMessage() for r in caplog.records if r.name == "tradebattle.activity"]
    assert lines == ['widget-key-made player=2 name="Sam" phone="iphone" from="testclient"']  # never the key
    assert TOKEN not in client.get("/widget").text
    assert client.get("/widget/iphone", follow_redirects=False).headers["location"] == "/widget"


def test_the_widget_page_needs_a_sign_in():
    client = TestClient(main.app)
    for method, path in (("get", "/widget"), ("post", "/widget/key"), ("post", "/widget/iphone"),
                         ("post", "/widget/key/remove")):
        response = getattr(client, method)(path, follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"].startswith("/login"), path


# ---------------------------------------------------------------------------
# One tap from the app: /widget?app=<word> and POST /widget/connect
# ---------------------------------------------------------------------------

WORD = "Pq3_x-" + "a" * 26  # what the app makes: 24 random bytes, URL-safe base64, 32 characters


def test_a_pairing_word_is_url_safe_and_of_sane_length():
    assert widget.valid_pairing_word(WORD)
    for bad in ("", "short", "a" * 65, "a" * 30 + "<b>", "a" * 30 + "/x", "a" * 30 + "%20"):
        assert not widget.valid_pairing_word(bad), bad


def test_the_connect_link_names_the_app_and_carries_no_key_in_its_fallback():
    link = widget.connect_link("tbw_abc-_123", WORD, "https://example.test/widget?connect=failed")
    assert link.startswith("intent://widget-key#Intent;scheme=tradebattle;package=com.tradebattle.app;")
    assert ";S.key=tbw_abc-_123;" in link and f";S.word={WORD};" in link and link.endswith(";end")
    fallback = link.split("S.browser_fallback_url=")[1]
    assert fallback == "https%3A%2F%2Fexample.test%2Fwidget%3Fconnect%3Dfailed;end"


def test_a_tap_on_the_widget_shows_the_one_tap_connect(page):
    client, _ = page
    shown = client.get(f"/widget?app={WORD}")
    assert "Connect the widget on this phone" in shown.text
    assert f'name="word" value="{WORD}"' in shown.text
    assert "form-action 'self' intent:" in shown.headers["content-security-policy"]  # the redirect goes to the app
    assert 'class="btn" type="submit">Make a widget key' in shown.text  # one primary button on the page
    plain = client.get("/widget")
    assert "Connect the widget on this phone" not in plain.text and "a tap on the widget connects it" in plain.text
    assert "form-action 'self';" in plain.headers["content-security-policy"]  # no intent: elsewhere
    odd = client.get("/widget", params={"app": "x" * 30 + '"><script>'})
    assert "Connect the widget on this phone" not in odd.text and "<script>" not in odd.text


def test_connect_hands_a_new_key_to_the_app_alone(page, caplog):
    client, made = page
    with caplog.at_level(logging.INFO):
        handed = client.post("/widget/connect", data={"word": WORD}, follow_redirects=False)
    assert handed.status_code == 303 and made == [2]
    assert handed.headers["location"] == (
        "intent://widget-key#Intent;scheme=tradebattle;package=com.tradebattle.app;"
        f"S.key=tbw_new-key-shown-once;S.word={WORD};"
        "S.browser_fallback_url=http%3A%2F%2Ftestserver%2Fwidget%3Fconnect%3Dfailed;end")
    assert handed.headers["cache-control"] == "no-store" and "tbw_" not in handed.text
    assert "tbw_new-key-shown-once" not in caplog.text  # logged as an event, never the key
    assert "is connected" in client.get("/widget?connected=1").text
    failed = client.get("/widget?connect=failed").text
    assert "did not open" in failed and "notice-ok" not in failed


def test_connect_needs_the_apps_pairing_word(page):
    client, made = page
    for word in ("", "short", "a" * 30 + "<"):
        refused = client.post("/widget/connect", data={"word": word}, follow_redirects=False)
        assert refused.status_code == 303 and refused.headers["location"] == "/widget", word
    assert made == []
    assert client.get("/widget/connect", follow_redirects=False).headers["location"] == "/widget"


def test_connect_needs_a_sign_in():
    response = TestClient(main.app).post("/widget/connect", data={"word": WORD}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"].startswith("/login")


ANDROID = ROOT / "android" / "app" / "src" / "main"


def test_the_app_receives_the_link_the_server_sends():
    """The scheme, host and extra names on both sides of the hand-off (app/widget.py and the app)."""
    connect = ANDROID / "java" / "com" / "tradebattle" / "app" / "ConnectActivity.kt"
    if not connect.exists():
        pytest.skip("no android/ folder")
    code = connect.read_text(encoding="utf-8")
    assert f'SCHEME = "{widget.ANDROID_SCHEME}"' in code and f'HOST = "{widget.CONNECT_HOST}"' in code
    assert 'getStringExtra("key")' in code and 'getStringExtra("word")' in code
    assert '"/widget?app=" +' in code and '"/widget?connected=1"' in code
    manifest = (ANDROID / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert f'android:host="{widget.CONNECT_HOST}"' in manifest and f'android:scheme="{widget.ANDROID_SCHEME}"' in manifest
    store = (ANDROID / "java" / "com" / "tradebattle" / "app" / "WidgetStore.kt").read_text(encoding="utf-8")
    assert "ByteArray(24)" in store and "URL_SAFE" in store  # 32 characters: a valid pairing word


def test_the_app_has_the_web_apps_shortcuts():
    shortcuts = ANDROID / "res" / "xml" / "shortcuts.xml"
    if not shortcuts.exists():
        pytest.skip("no android/ folder")
    web = json.loads((ROOT / "static" / "manifest.json").read_text(encoding="utf-8"))["shortcuts"]
    paths = re.findall(r'android:data="https://tradebattle-4c7k\.onrender\.com(/[^"]*)"', shortcuts.read_text(encoding="utf-8"))
    assert paths == [s["url"] for s in web]
    strings = (ANDROID / "res" / "values" / "strings.xml").read_text(encoding="utf-8").replace("\\'", "'")
    for s in web:
        assert f">{s['name']}</string>" in strings and f">{s['short_name']}</string>" in strings


def css_hex(token: str) -> str:
    """The dark theme's value of a token (the first one in app.css, in :root)."""
    return re.search(rf"--{token}:\s*(#[0-9A-F]{{6}})\b", CSS).group(1)


def test_the_widget_setup_screen_has_the_sites_buttons():
    """Grey buttons with accent text, one filled accent button, and the site's small radius."""
    colours = ANDROID / "res" / "values" / "colors.xml"
    if not colours.exists():
        pytest.skip("no android/ folder")
    xml = colours.read_text(encoding="utf-8")
    for name, token in (("tb_accent", "a-fill"), ("tb_accent_hi", "a-hi"), ("tb_surface_3", "surface-3")):
        assert f'<color name="{name}">{css_hex(token)}</color>' in xml, name
    radius = re.search(r"--radius-sm:\s*(\d+)px", CSS).group(1)
    for drawable in ("button_accent", "button_grey", "field_bg"):
        assert f'android:radius="{radius}dp"' in (ANDROID / "res" / "drawable" / f"{drawable}.xml").read_text(encoding="utf-8")
    layout = (ANDROID / "res" / "layout" / "activity_widget_key.xml").read_text(encoding="utf-8")
    # Connect and Done are filled in the layout; the code keeps only one of them filled at a time.
    assert layout.count("@drawable/button_accent") == 2 and layout.count("@drawable/button_grey") == 5
    assert layout.count('android:textColor="@color/tb_accent_hi"') == 5 and "backgroundTint" not in layout
    code = (ANDROID / "java" / "com" / "tradebattle" / "app" / "WidgetKeyActivity.kt").read_text(encoding="utf-8")
    assert "filled(connect, needsKey, accent)" in code and "filled(done, !needsKey, accent)" in code


def test_the_widget_picker_shows_the_widget_not_the_icon():
    info = ANDROID / "res" / "xml" / "tradebattle_widget_info.xml"
    if not info.exists():
        pytest.skip("no android/ folder")
    text = info.read_text(encoding="utf-8")
    assert 'android:previewLayout="@layout/widget_preview"' in text  # Android 12 and later
    assert 'android:previewImage="@drawable/widget_preview"' in text  # older Android
    layout = (ANDROID / "res" / "layout" / "widget_preview.xml").read_text(encoding="utf-8")
    # The picker inflates the preview with RemoteViews, which refuses other view classes (even a plain View).
    assert set(re.findall(r"<([A-Za-z.]+)[\s/>]", layout)) <= {"LinearLayout", "FrameLayout", "TextView", "ImageView"}
    assert (ANDROID / "res" / "drawable-nodpi" / "widget_preview.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    xml = (ANDROID / "res" / "values" / "colors.xml").read_text(encoding="utf-8")
    for name, token in (("tb_p1", "p1"), ("tb_p2", "p2"), ("tb_surface", "surface"), ("tb_pos", "pos"), ("tb_neg", "neg")):
        assert f'<color name="{name}">{css_hex(token)}</color>' in xml, name


WIDGETS = {  # receiver: (provider info, preview name)
    "TradeBattleWidgetReceiver": ("tradebattle_widget_info", "widget_preview"),
    "YouWidgetReceiver": ("you_widget_info", "you_widget_preview"),
    "RivalWidgetReceiver": ("rival_widget_info", "rival_widget_preview"),
    "DeskWidgetReceiver": ("desk_widget_info", "desk_widget_preview"),
    "OrdersWidgetReceiver": ("orders_widget_info", "orders_widget_preview"),
    "HoursWidgetReceiver": ("hours_widget_info", "hours_widget_preview"),
}


def test_every_widget_is_declared_with_a_real_preview_and_its_setup_screen():
    manifest = ANDROID / "AndroidManifest.xml"
    if not manifest.exists():
        pytest.skip("no android/ folder")
    xml = manifest.read_text(encoding="utf-8")
    folder = ANDROID / "java" / "com" / "tradebattle" / "app"
    main_kt = (folder / "TradeBattleWidget.kt").read_text(encoding="utf-8")
    kotlin = main_kt + (folder / "DeskWidget.kt").read_text(encoding="utf-8")
    # what redraws them and what stops the refresh when none is left both go by these two lists
    assert set(re.findall(r"(\w+Receiver)::class", main_kt.split("val RECEIVERS", 1)[1].split("\n\n", 1)[0])) == set(WIDGETS)
    for receiver, (info, preview) in WIDGETS.items():
        # TradeBattleWidgetReceiver keeps its first name: widgets already on a home screen are bound to it
        assert f'android:name=".{receiver}"' in xml and f"@xml/{info}" in xml, receiver
        assert f"class {receiver} : TradeBattleReceiver()" in kotlin, receiver
        text = (ANDROID / "res" / "xml" / f"{info}.xml").read_text(encoding="utf-8")
        assert f'android:previewLayout="@layout/{preview}"' in text and f'android:previewImage="@drawable/{preview}"' in text
        assert 'android:configure="com.tradebattle.app.WidgetKeyActivity"' in text and "reconfigurable" in text
        layout = (ANDROID / "res" / "layout" / f"{preview}.xml").read_text(encoding="utf-8")
        assert set(re.findall(r"<([A-Za-z.]+)[\s/>]", layout)) <= {"LinearLayout", "FrameLayout", "TextView", "ImageView"}
        # the preview stands on the same glass as the widget, in its colours, light or dark with the phone
        assert 'android:background="@drawable/glass_phone"' in layout and "@color/tb_" not in layout, preview
        for folder in ("drawable-nodpi", "drawable-night-nodpi"):
            assert (ANDROID / "res" / folder / f"{preview}.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# The widgets' glass

# Android 12 and later tint the glass with the wallpaper's neutrals (res/color-v31). Their exact values
# follow the wallpaper; Material's baseline tones stand in for them: neutral 10 and neutral 99.
MONET = {"system_neutral1_900": "1C1B1F", "system_neutral1_10": "FFFBFE"}


def rgb(hex6: str) -> list[float]:
    return [int(hex6[i:i + 2], 16) / 255 for i in (0, 2, 4)]


def lum(colour: list[float]) -> float:
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in colour]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def over(top: str, bottom: list[float]) -> list[float]:
    """#RRGGBB or #AARRGGBB laid over a colour, as Android blends them."""
    v = top.lstrip("#")
    alpha = int(v[:2], 16) / 255 if len(v) == 8 else 1.0
    return [t * alpha + b * (1 - alpha) for t, b in zip(rgb(v[-6:]), bottom)]


def ratio(text: str, ground: list[float]) -> float:
    a, b = lum(over(text, ground)), lum(ground)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def glass_colours(night: bool) -> dict[str, str]:
    xml = (ANDROID / "res" / ("values-night" if night else "values") / "glass.xml").read_text(encoding="utf-8")
    return dict(re.findall(r'<color name="glass_(\w+)">(#[0-9A-F]{6,8})</color>', xml))


def palette_kt() -> str:
    return (ANDROID / "java" / "com" / "tradebattle" / "app" / "Palette.kt").read_text(encoding="utf-8")


def kt_colour(name: str) -> str:
    """A colour constant in Palette.kt as #AARRGGBB, or #RRGGBB when it is opaque."""
    v = re.search(rf"val {name} = Color\(0x([0-9A-F]{{8}})\)", palette_kt()).group(1)
    return "#" + (v[2:] if v.startswith("FF") else v)


def players(which: str) -> dict[str, str]:
    block = palette_kt().split(f"val {which}Players", 1)[1].split(")\n", 1)[0]
    return {token: "#" + hex6 for token, hex6 in re.findall(r'"(p\d)" to Color\(0xFF([0-9A-F]{6})\)', block)}


def test_the_widget_glass_colours_are_the_same_in_code_and_in_the_previews():
    if not (ANDROID / "res" / "values" / "glass.xml").exists():
        pytest.skip("no android/ folder")
    dark, light = glass_colours(night=True), glass_colours(night=False)
    assert (dark["ink"], dark["dim"]) == (kt_colour("GlassDarkInk"), kt_colour("GlassDarkDim"))
    assert (light["ink"], light["dim"]) == (kt_colour("GlassLightInk"), kt_colour("GlassLightDim"))
    assert (dark["pos"], dark["neg"]) == (kt_colour("DarkGain"), kt_colour("GlassDarkLoss"))
    assert (light["pos"], light["neg"]) == (kt_colour("LightGain"), kt_colour("LightLoss"))
    for token in ("p1", "p2"):
        assert dark[token] == players("Dark")[token] and light[token] == players("Light")[token], token
    # gains stay the site's emerald; losses on smoked glass are a lighter rose (see the contrast test below)
    assert "else if (glassy) tone(GlassDarkLoss, LightLoss) else tone(DarkLoss, LightLoss)" in palette_kt()


def test_the_widgets_terminals_are_the_sites():
    """Palette.kt's Term: each LARP terminal's page, words, headings and warnings, its frame, and text that reads on it."""
    if not (ANDROID / "res" / "drawable" / "term_slate.xml").exists():
        pytest.skip("no android/ folder")

    def block(selector: str) -> str:
        return re.search(re.escape(selector) + r"[^{]*\{(.*?)\}", CSS, re.S).group(1)

    def token(name: str, css: str) -> str:
        return re.search(rf"--{name}:\s*#([0-9A-F]{{6}})", css).group(1)

    larp = re.search(r'^:root\[data-style="larp"\] \{(.*?)\}', CSS, re.S | re.M).group(1)
    gain, loss = kt_colour("TermGain"), kt_colour("TermLoss")
    assert (gain, loss) == ("#" + token("pos", larp), "#" + token("neg", larp))
    for term in ("slate", "amber", "green", "navy"):
        css = larp if term == "slate" else block(f':root[data-style="larp"][data-term="{term}"]')
        bg, text, dim, info, warn = (token(n, css) for n in ("bg", "text", "text-dim", "info", "warn"))
        assert f"{term.upper()}(0xFF{bg}, 0xFF{text}, 0xFF{dim}, 0xFF{info}, 0xFF{warn}, R.drawable.term_{term})" in palette_kt(), term
        plate_xml = (ANDROID / "res" / "drawable" / f"term_{term}.xml").read_text(encoding="utf-8")
        assert f'android:color="#{bg}"' in plate_xml and f'android:color="#{token("border-strong", css)}"' in plate_xml, term
        for colour in (text, dim, info, warn, gain[1:], loss[1:], *(c[1:] for c in players("Dark").values())):
            assert ratio("#" + colour, rgb(bg)) >= 4.5, (term, colour)
        assert ratio("#" + bg, rgb(info)) >= 4.5, term  # the chosen button: the page's colour on the heading's


def plate(fill: str, monet: bool) -> tuple[str, float]:
    """A glass fill (res/color or res/color-v31): its colour as #RRGGBB and its alpha."""
    xml = (ANDROID / "res" / ("color-v31" if monet else "color") / f"{fill}.xml").read_text(encoding="utf-8")
    alpha = float(re.search(r'android:alpha="([\d.]+)"', xml).group(1))
    colour = re.search(r'android:color="([^"]+)"', xml).group(1)
    return "#" + MONET[colour.removeprefix("@android:color/")] if monet else colour, alpha


def edge(glass: str, angle: int) -> str:
    """The top sheen (angle 270) or bottom shade (angle 90) of drawable/glass_*_edges.xml, at its strongest."""
    xml = (ANDROID / "res" / "drawable" / f"glass_{glass}_edges.xml").read_text(encoding="utf-8")
    return re.search(rf'android:angle="{angle}"[^/]*?android:startColor="(#[0-9A-F]{{8}})"', xml, re.S).group(1)


# (fill, glass, the worst wallpaper behind it). The clearer light glass is used only on a wallpaper Android
# marks for dark text: at most 5% of it may fall below 5.5:1 against black, so #828282 bounds the rest.
GLASSES = [("glass_dark_fill", "dark", "#FFFFFF"), ("glass_light_fill", "light", "#000000"),
           ("glass_light_clear_fill", "light", "#828282")]


@pytest.mark.parametrize("fill,glass,wallpaper", GLASSES)
@pytest.mark.parametrize("monet", [False, True], ids=["android-8-to-11", "android-12-tinted"])
def test_widget_text_reads_on_glass_over_any_wallpaper(fill, glass, wallpaper, monet):
    """A widget cannot blur what is behind it (RemoteViews have no blur), so its glass is a see-through
    plate under a sheen and a shade. Over the worst wallpaper, text keeps 7:1, small grey text 4.5:1, and
    gains, losses and player names 3:1; where the sheen or shade is strongest (the very top or bottom
    edge), text and small grey text still keep 4.5:1."""
    if not (ANDROID / "res" / "color" / f"{fill}.xml").exists():
        pytest.skip("no android/ folder")
    colour, alpha = plate(fill, monet)
    ground = over("#%02X" % round(alpha * 255) + colour.lstrip("#"), rgb(wallpaper.lstrip("#")))
    text = glass_colours(night=glass == "dark")
    marks = {"ink": 7.0, "dim": 4.5, "pos": 3.0, "neg": 3.0}
    marks |= {f"player {token}": 3.0 for token in players("Dark" if glass == "dark" else "Light")}
    colours = text | {f"player {t}": c for t, c in players("Dark" if glass == "dark" else "Light").items()}
    for name, least in marks.items():
        assert ratio(colours[name], ground) >= least, (name, round(ratio(colours[name], ground), 2))
    for angle in (270, 90):
        shaded = over(edge(glass, angle), ground)
        for name in ("ink", "dim"):
            assert ratio(text[name], shaded) >= 4.5, (name, angle, round(ratio(text[name], shaded), 2))


def test_the_widget_setup_screen_offers_every_look():
    layout_file = ANDROID / "res" / "layout" / "activity_widget_key.xml"
    if not layout_file.exists():
        pytest.skip("no android/ folder")
    layout = layout_file.read_text(encoding="utf-8")
    for view in ("surface_glass", "surface_solid", "glass_auto", "glass_dark", "glass_light",
                 "theme_graphite", "theme_black", "theme_phone", "background_hint",
                 "surface_terminal", "term_slate", "term_amber", "term_green", "term_navy",
                 "scope_all", "scope_one", "rows_roomy", "rows_compact"):
        assert f'android:id="@+id/{view}"' in layout, view
    store = (ANDROID / "java" / "com" / "tradebattle" / "app" / "WidgetStore.kt").read_text(encoding="utf-8")
    # every widget turns to glass picked from the wallpaper; an earlier Solid theme is kept under Solid
    assert '"surface"' in store and '"glass"' in store and "Surface.GLASS" in store and "Glass.WALLPAPER" in store
    strings = (ANDROID / "res" / "values" / "strings.xml").read_text(encoding="utf-8")
    for name in ("surface_glass", "surface_solid", "glass_auto", "hint_glass_auto", "hint_solid", "surface_terminal", "hint_terminal"):
        assert f'<string name="{name}">' in strings, name


def test_the_widget_retries_soon_and_says_why_it_failed():
    """A sleeping server or database, or a deploy's restart, must not leave the widget empty for half an hour."""
    folder = ANDROID / "java" / "com" / "tradebattle" / "app"
    if not folder.exists():
        pytest.skip("no android/ folder")
    refresh = (folder / "Refresh.kt").read_text(encoding="utf-8")
    assert refresh.count("setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)") == 2
    assert "Result.retry()" in refresh and 'Answer.Unreachable("HTTP $code")' in refresh
    widget_kt = (folder / "TradeBattleWidget.kt").read_text(encoding="utf-8")
    assert "actionRunCallback<RefreshAction>()" in widget_kt and "Tap to try again" in widget_kt
    # the last day ticks on the phone's own clock, without waking the app every minute
    for name in ("widget_countdown", "widget_countdown_mono"):
        countdown = (ANDROID / "res" / "layout" / f"{name}.xml").read_text(encoding="utf-8")
        assert "<Chronometer" in countdown and 'android:countDown="true"' in countdown, name
    assert "setChronometerCountDown" in widget_kt


def test_release_builds_read_only_the_live_site():
    gradle = ROOT / "android" / "app" / "build.gradle.kts"
    if not gradle.exists():
        pytest.skip("no android/ folder")
    text = gradle.read_text(encoding="utf-8")
    strings = (ANDROID / "res" / "values" / "strings.xml").read_text(encoding="utf-8")
    site = re.search(r'<string name="site_url"[^>]*>(https://[^<]+?)/?</string>', strings).group(1)
    default = re.search(r"defaultConfig \{(.*?)\n    \}", text, re.S).group(1)
    assert f'buildConfigField("String", "WIDGET_SITE", "\\"{site}\\"")' in default
    release = re.search(r'getByName\("release"\) \{(.*?)\n        \}', text, re.S).group(1)
    assert "WIDGET_SITE" not in release  # only a debug build may point at a stand-in
    # plain http only in debug builds, and only to the emulator's host
    assert "networkSecurityConfig" not in (ANDROID / "AndroidManifest.xml").read_text(encoding="utf-8")
    debug = (ROOT / "android" / "app" / "src" / "debug" / "res" / "xml" / "debug_network.xml").read_text(encoding="utf-8")
    assert re.findall(r"<domain[^>]*>([^<]+)</domain>", debug) == ["10.0.2.2"]


def test_the_app_takes_shared_screenshots_like_the_web_app():
    """Removing the website copy must not lose Share -> TradeBattle (the web manifest's share_target)."""
    manifest = ANDROID / "AndroidManifest.xml"
    if not manifest.exists():
        pytest.skip("no android/ folder")
    web = json.loads((ROOT / "static" / "manifest.json").read_text(encoding="utf-8"))["share_target"]
    strings = (ANDROID / "res" / "values" / "strings.xml").read_text(encoding="utf-8")
    raw = re.search(r'<string name="share_target"[^>]*>(.+?)</string>', strings).group(1)
    app = json.loads(raw.replace('\\"', '"'))
    site = re.search(r'<string name="site_url"[^>]*>(https://[^<]+?)/?</string>', strings).group(1)
    assert app["action"] == site + web["action"]  # a full address: Chrome checks its origin
    assert (app["method"], app["enctype"]) == (web["method"], web["enctype"])
    assert [f["name"] for f in app["params"]["files"]] == [f["name"] for f in web["params"]["files"]]
    assert set(app["params"]["files"][0]["accept"]) == {"image/*", "video/*"} <= set(web["params"]["files"][0]["accept"])
    text = manifest.read_text(encoding="utf-8")
    launcher = re.search(r'<activity\s+android:name="\.SiteActivity"(.*?)</activity>', text, re.S).group(1)
    assert 'android:name="android.support.customtabs.trusted.METADATA_SHARE_TARGET"' in launcher
    assert 'android:resource="@string/share_target"' in launcher
    for action in ("SEND", "SEND_MULTIPLE"):
        assert f'<action android:name="android.intent.action.{action}" />' in launcher
    for kind in ("image/*", "video/*"):
        assert f'<data android:mimeType="{kind}" />' in launcher


def test_the_app_switches_its_icon_from_the_sites_link():
    """Appearance -> Home Screen icon -> Use it in the Android app: the link, the app's screen
    that asks, and one launcher entry per style, the Graphite one under the name it had up to 1.4."""
    from app import main

    code_dir = ANDROID / "java" / "com" / "tradebattle" / "app"
    if not code_dir.exists():
        pytest.skip("no android/ folder")
    link = main.android_icon_link("mono")
    assert link == "intent://icon?style=mono#Intent;scheme=tradebattle;package=com.tradebattle.app;end"
    activity = (code_dir / "IconActivity.kt").read_text(encoding="utf-8")
    assert 'SCHEME = "tradebattle"' in activity and 'HOST = "icon"' in activity
    assert 'getQueryParameter("style")' in activity and "style !in Icons.STYLES" in activity
    icons = (code_dir / "Icons.kt").read_text(encoding="utf-8")
    styles = re.search(r"STYLES = listOf\(([^)]*)\)", icons).group(1)
    assert re.findall(r'"(\w+)"', styles) == list(main.ICONS)
    manifest = (ANDROID / "AndroidManifest.xml").read_text(encoding="utf-8")
    aliases = re.findall(r'<activity-alias\s+android:name="([^"]+)"\s+android:enabled="(\w+)"', manifest)
    assert aliases == [("com.google.androidbrowserhelper.trusted.LauncherActivity", "true"),
                       *((f".Icon{style.capitalize()}", "false") for style in main.ICONS[1:])]
    assert manifest.count('android:targetActivity=".SiteActivity"') == len(main.ICONS)
    assert manifest.count("android.intent.category.LAUNCHER") == len(main.ICONS)  # only the entries, not SiteActivity
    for name, _ in aliases[1:]:
        assert f'"com.tradebattle.app{name}"' in icons, name
    for style in main.ICONS:
        mipmap = "ic_launcher" + ("" if style == "graphite" else f"_{style}")
        xml = (ANDROID / "res" / "mipmap-anydpi-v26" / f"{mipmap}.xml").read_text(encoding="utf-8")
        assert f"@drawable/ic_fg_{style}" in xml and "@drawable/ic_launcher_mono" in xml, style
    shortcuts = (ANDROID / "res" / "xml" / "shortcuts.xml").read_text(encoding="utf-8")
    assert shortcuts.count('android:targetClass="com.tradebattle.app.SiteActivity"') == 4
    for name in re.findall(r'android:icon="@mipmap/(\w+)"', shortcuts):
        assert f"@drawable/{name}" in (ANDROID / "res" / "mipmap-anydpi-v26" / f"{name}.xml").read_text(encoding="utf-8")
    strings = (ANDROID / "res" / "values" / "strings.xml").read_text(encoding="utf-8")
    assert '<string name="start_url" translatable="false">https://tradebattle-4c7k.onrender.com/start</string>' in strings
    assert 'android:value="@string/start_url"' in manifest
