"""Render every page in every state a week can be in, and check the markup and the words.

There is no browser here on purpose. Each page is requested over HTTP
(in-process), parsed with an HTML5 parser and checked for:
  - markup the parser has to repair, duplicate ids, labels and links that
    point at nothing, inputs without a label, images without alt text;
  - template leftovers and awkward text ("None", "1 trades", "{{", ...);
  - the sentence each state is supposed to show.

It builds its own throw-away database next to the one in DATABASE_URL (named
tradebattle_pages_plain and _long), so the data you look at is never touched, and replays
recorded readings instead of calling the model. Two runs: ordinary names, and
long names with a four-figure weekly return.

    python scripts/check_pages.py               both runs; exits 1 on any problem
    python scripts/check_pages.py --out pages   also keep the HTML of every page

Needs html5lib (requirements-dev.txt). Refuses a non-local database server
unless --force is given.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
PAGES_DB = "tradebattle_pages"
# Passcodes for the throw-away database only (made up for these checks, never used anywhere else).
ADMIN_CODE, RIVAL_CODE, GONE_CODE = "check-pages-admin-11", "check-pages-rival-22", "check-pages-gone-44"
KEY_SECRET = "check-pages-only-key-encryption-secret"
OWN_KEY = "own-key-for-check-pages-0123456789"  # never sent anywhere: the key check is replaced below

# Text that should never reach a page. Checked against the visible text only.
SUSPICIOUS = [
    r"\bNone\b", r"\bnan\b", r"\{\{", r"\}\}", r"\{%", r"%\}", r"\[\]", r"Decimal\(", r"datetime\(",
    r"\b1 (?:trades|cells|rows|weeks|fills|captures|calls)\b", r"\s[,.;:](?!\d)", r"\(\s", r"\s\)",
    r"undefined", r"\bTrue\b", r"\bFalse\b", r"&[a-z]+;", r"—%", r"\+−", r"−\+", r"\.\.(?!\.)",
]


def database_urls(force: bool, name: str) -> tuple[str, str]:
    """(server URL to create the database with, URL of the throw-away database)."""
    # Read .env directly: importing the app here would cache its settings, and the
    # app would then talk to this database instead of the throw-away one.
    from dotenv import dotenv_values

    url = os.environ.get("DATABASE_URL") or dotenv_values(ROOT / ".env").get("DATABASE_URL") or ""
    parts = urlsplit(url.replace("postgresql+psycopg://", "postgresql://"))
    if parts.hostname not in ("127.0.0.1", "localhost", "::1") and not force:
        raise SystemExit(f"DATABASE_URL points at '{parts.hostname}', not a local server. Refusing without --force.")
    admin = urlunsplit(parts._replace(path="/postgres"))
    return admin, urlunsplit(parts._replace(path="/" + name))


# ---------------------------------------------------------------------------
# One run: build the states, request the pages
# ---------------------------------------------------------------------------

def run_variant(variant: str, out: Path | None, force: bool) -> int:
    database = f"{PAGES_DB}_{variant}"  # one each: the two runs go side by side
    admin, target = database_urls(force, database)
    import psycopg

    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {database}")
    storage = Path(tempfile.mkdtemp(prefix="tradebattle-pages-"))
    os.environ.update(DATABASE_URL=target, STORAGE_BACKEND="local", STORAGE_LOCAL_DIR=str(storage),
                      APP_TIMEZONE="Europe/Sofia")
    # Blank, not removed: app.config loads .env, which would put a real key back.
    os.environ.update(GEMINI_API_KEY="", GEMINI_MODEL="", ADMIN_PASSCODE=ADMIN_CODE,
                      # Groq answers from recorded readings (below); the secret is for this database only.
                      GROQ_API_KEY="replay", GROQ_MODEL="fixture-replay-groq", KEY_ENCRYPTION_SECRET=KEY_SECRET,
                      RESEND_API_KEY="", FEEDBACK_EMAIL_TO="", FEEDBACK_EMAIL_FROM="")
    long_names = variant == "long"
    p1, p2 = ("Maximilian", "Alexandria-Rose") if long_names else ("David", "Rival")
    seed = [sys.executable, "-m", "app.seed", "--player1", p1, "--player2", p2]
    if long_names:
        seed += ["--battle", "The Great Paper Trading Battle", "--season", "Season 1 (winter, no options)"]
    for command in ([sys.executable, "-m", "alembic", "upgrade", "head"], seed):
        subprocess.run(command, check=True, cwd=ROOT, env=os.environ.copy(), capture_output=True)

    sys.path.insert(0, str(ROOT))
    spec = importlib.util.spec_from_file_location("e2e_sample", ROOT / "scripts" / "e2e_sample.py")
    e2e = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(e2e)

    import time
    from contextlib import contextmanager

    from fastapi.testclient import TestClient
    from sqlalchemy import delete, func, select

    from app import auth, doctor, edits, films, jobs, keys, options, rulebook, services
    from app import main as web
    from app.groq import GroqClient
    from app.db import new_session
    from app.config import get_settings
    from app.models import (MarketVote, MarketWeek,
        ApiUsage, Extraction, Feedback, Film, Insight, Participant, Player, PlayerKey, Season, SignIn, StoredPicture,
        Submission, Week, Trade, TradeChange,
    )
    from tests import sample

    with new_session() as db:
        ctx = services.load_context(db)
        first, second = ctx.players
        monday = ctx.current.week_start
        friday_close = services.breakdown_opens(ctx.current)
        if not (first.is_admin and not second.is_admin):
            raise SystemExit(f"{variant}: the seed should make the first player the admin")
        auth.set_passcode(db, db.get(Player, second.id), RIVAL_CODE)
        options.write(db, "market", {"on": False})  # it would open over every page; section 9c turns it on
        db.commit()
    # The breakdown opens at Friday's market close. Pages are checked as on the Saturday after,
    # whatever day this runs, and the locked state on the Wednesday before.
    services.now = lambda: friday_close + timedelta(hours=20)
    david_samples, rival_samples = e2e.build_samples(monday)
    web.app.dependency_overrides[web.get_gemini] = lambda: e2e.replay_client(david_samples + rival_samples)
    web.app.dependency_overrides[web.get_groq] = lambda: e2e.replay_groq_client(david_samples + rival_samples)
    # Nothing here may reach Groq: the Status page's key check and a player's key check answer locally.
    GroqClient.check_model = lambda self: (True, f"The key is accepted and the model '{self.model}' exists.")
    checked: list[str] = []

    def fake_key_check(provider: str, key: str, settings) -> None:
        checked.append(provider)
        if key != OWN_KEY:
            raise keys.KeyProblem(f"{keys.PROVIDERS[provider]} did not accept this key. Copy it again from {keys.WHERE_TO_GET[provider]}.")

    web.key_checker = fake_key_check
    services.own_client = lambda provider, key, settings: e2e.replay_groq_client(
        david_samples + rival_samples, model="fixture-replay-own-key")
    client = TestClient(web.app, follow_redirects=False)  # the first player, the admin
    rival = TestClient(web.app, follow_redirects=False)   # the second player
    pages: list[tuple[str, int, str, str]] = []  # (state, status, path, html)
    expected: dict[str, list[str]] = {}

    def snap(state: str, path: str, method: str = "get", status: int = 200, expect=(), by=None, **kw) -> None:
        response = getattr(by or client, method)(path, **kw)
        if response.status_code != status:
            raise SystemExit(f"{variant}/{state}: {method.upper()} {path} answered {response.status_code}, expected {status}")
        pages.append((state, response.status_code, path, response.text))
        expected[state] = [e.format(p1=p1, p2=p2) for e in expect]

    @contextmanager
    def budget_spent(providers=("gemini", "groq")):
        """Use up today's shared model calls, so a page shows the failure a player really meets."""
        before = {}
        day = services.quota_day()
        with new_session() as db:
            for provider in providers:
                usage = db.get(ApiUsage, (day, provider)) or ApiUsage(day=day, provider=provider, calls=0)
                before[provider] = usage.calls
                usage.calls = services.daily_cap(db, provider, get_settings())
                db.add(usage)
            db.commit()
        try:
            yield
        finally:
            with new_session() as db:
                for provider, calls in before.items():
                    db.get(ApiUsage, (day, provider)).calls = calls
                db.commit()

    def settle(submission_id: int) -> None:
        deadline = time.monotonic() + 120
        while 'data-reading="running"' in client.get(f"/submit/{submission_id}/confirm").text:
            if time.monotonic() > deadline:
                raise SystemExit(f"{variant}: reading never stopped")
            time.sleep(0.1)

    def sign_in(browser, code: str, state: str = "") -> None:
        response = browser.post("/login", data={"passcode": code, "next": "/"})
        if response.status_code != 303 or auth.COOKIE not in browser.cookies:
            raise SystemExit(f"{variant}: signing in with {code} answered {response.status_code}")

    def must(condition: bool, what: str) -> None:
        if not condition:
            raise SystemExit(f"{variant}: {what}")

    # 0. Signing in
    away = client.get("/history")
    must(away.status_code == 303 and away.headers["location"] == "/login?next=%2Fhistory",
         "a signed-out visit should go to the sign-in page and back")
    snap("login", "/login?next=/history", expect=["Sign in", "Passcode", "stays signed in for a year"])
    snap("login_wrong", "/login", method="post", status=400, data={"passcode": "maple-river-42", "next": "/"},
         expect=["That passcode does not match anyone."])
    snap("login_empty", "/login", method="post", status=400, data={"passcode": " ", "next": "/"},
         expect=["Type your passcode."])
    snap("install", "/install", by=TestClient(web.app, follow_redirects=False),
         expect=["Install TradeBattle", "iPhone", "Add to Home Screen", "Android", "Install app", "share straight from your gallery"])
    must("Signed in" not in pages[-1][3] and "back-link" not in pages[-1][3],
         "the install page is open to anyone, names nobody and has no way back into Settings")
    must('href="/install"' in client.get("/login").text, "the sign-in page should link to the install page")
    sign_in(client, " Check Pages ADMIN 11 ")  # capitals and spaces do not matter
    sign_in(rival, RIVAL_CODE)
    must(client.get("/login").status_code == 303, "the sign-in page should send a signed-in player on")

    # 1. Nothing submitted yet, and the error pages
    snap("home_empty", "/", expect=["Waiting for {p1} and {p2}", "{p2} have not sent a day of this week yet", "Submit a day", "No return yet",
                                    "No confirmed weeks yet", "You"])
    must('href="/admin"' in pages[-1][3] and 'href="/admin/players"' not in pages[-1][3], "the admin has one tab of their own, Control")
    snap("settings_admin", "/settings", expect=["You", "Profile and records", "{p1}", "Signed in on this device", "runs the battle",
                                                "This device", "Appearance", "Graphite, Ocean", "Home-screen widget",
                                                "Install the app", "Your AI keys", "Running the battle", "Everything about the app",
                                                "Send feedback", "Sign out"])
    must('aria-current="page"' in pages[-1][3] and 'href="/settings" aria-current="page"' in pages[-1][3],
         "the Settings tab should be the current one")
    snap("home_empty_player", "/", by=rival, expect=["{p2} have not sent a day of this week yet", "You"])
    snap("settings_player", "/settings", by=rival, expect=["{p2}", "Signed in on this device", "Appearance",
                                                           "Your AI keys", "Send feedback", "Sign out"])
    must('href="/admin"' not in pages[-1][3] and "Running the battle" not in pages[-1][3],
         "a player should not see the admin's pages")
    snap("admin_back", "/admin/players", expect=["Players"])
    must('<a class="back-link" href="/admin">' in pages[-1][3] and 'href="/admin" aria-current="page"' in pages[-1][3],
         "a page under Control should lead back to it and keep its tab lit")
    snap("submit_player", "/submit", by=rival, expect=["Submit a day", "Trading day", "No trades this day",
                                                       "Send pictures", "Balance History"])
    must('name="player_id" value="' in pages[-1][3] and "<select id=\"player_id\"" not in pages[-1][3],
         "a player's Submit form should have no player choice")
    snap("status_player", "/status", by=rival, status=403, expect=["Only the admin can open this page."])
    snap("history_empty", "/history", expect=["waiting"])
    snap("submit_empty", "/submit", expect=["Which TradingView tabs to send", "Gemini key or model name is not set",
                                            "Trading day"])
    must("<select id=\"player_id\"" not in pages[-1][3] and "Sending for" not in pages[-1][3],
         "the admin's own Submit form should not offer other players")
    snap("submit_for_player", f"/submit?player={second.id}", expect=["Sending for {p2}", "Send yours instead"])
    snap("submit_not_for_others", f"/submit?player={first.id}", by=rival, expect=["Submit a day"])
    must(f'name="player_id" value="{second.id}"' in pages[-1][3] and "Sending for" not in pages[-1][3],
         "a player who names someone else should still get their own form")
    snap("days_empty", "/days", expect=["Who has sent what", "{p1}", "{p2}", "{p1}'s days", "Weeks", "Days"])
    snap("days_player", f"/days?player={second.id}", by=rival, expect=["{p2}'s days", "Submit a day"])
    marked = rival.post("/days/no-trades", data={"player_id": str(second.id), "day": str(monday), "notes": "Flat"})
    must(marked.status_code == 303, f"marking a day without trades answered {marked.status_code}")
    snap("days_no_trades", marked.headers["location"], by=rival,
         expect=["is in as a day without trades", "Undo no trades", "Flat"])
    must(rival.post("/days/no-trades", data={"player_id": str(first.id), "day": str(monday)}).status_code == 403,
         "a player should not mark another player's day")
    rival.post("/days/no-trades/clear", data={"player_id": str(second.id), "day": str(monday)})
    snap("week_empty", f"/week/{monday}", expect=["Available once every player has confirmed this week."])
    snap("status", "/status", expect=["GEMINI_API_KEY is not set", "Needs GEMINI_API_KEY and GEMINI_MODEL."])
    snap("not_found_week", "/week/2020-01-06", status=404, expect=["That week is not part of this season."])
    snap("not_found_route", "/no-such-page", status=404, expect=["There is no page at this address."])
    snap("not_found_submission", "/submit/999999/confirm", status=404, expect=["That submission does not exist."])
    snap("not_allowed", "/history", method="post", status=405, expect=["only takes form submissions"])
    snap("submit_refused", "/submit", method="post", status=400,
         data={"player_id": "", "week_start": "", "end_equity": "abc"},
         expect=["Nothing was sent.", "Choose the pictures again",
                 "Choose the day you are sending pictures for."])
    snap("submit_refused_player", "/submit", method="post", status=400, by=rival,
         data={"player_id": str(first.id), "week_start": str(monday), "end_equity": "100"},
         expect=["You can only upload your own pictures."])

    # 2. The first player uploads: the reading page in each of its states
    david_id = e2e.upload(client, first, monday, david_samples, sample.DAVID_END_EQUITY)
    with new_session() as db:
        sub = db.get(Submission, david_id)
        last = [c for c in sub.captures if c.is_extractable][-1]
        last_id = last.id
        db.execute(delete(Extraction).where(Extraction.capture_id == last.id, Extraction.pass_no == 2))
        db.commit()
        db.refresh(sub)
        services.set_reading(db, sub, "running", note="Google asked us to wait 24 seconds before the next reading.")
    with jobs._lock:
        jobs._running.add(david_id)
    snap("reading_running", f"/submit/{david_id}/confirm", expect=["5 of 6", "readings done", "wait 24 seconds"])
    with jobs._lock:
        jobs._running.discard(david_id)
    snap("reading_stalled", f"/submit/{david_id}/confirm", expect=["Reading stopped before it finished", "Read the rest"])
    with budget_spent():
        client.post(f"/submit/{david_id}/read")
        settle(david_id)
        snap("reading_failed", f"/submit/{david_id}/confirm",
             expect=["shared readings are used up (Gemini 18 of 18, Groq 300 of 300 calls)",
                     "Add your own free Gemini or Groq key under Your keys", "More at", "Read the rest"])
        snap("submit_spent", "/submit", expect=["0 of 318 readings left today",
                                                "Add your own free Gemini or Groq key"])
    # Gemini used up, Groq not: Groq reads both passes of the capture
    with new_session() as db:
        db.execute(delete(Extraction).where(Extraction.capture_id == last_id))
        db.commit()
    with budget_spent(("gemini",)):
        client.post(f"/submit/{david_id}/read")
        e2e.wait_for_reading(client, david_id)
    with new_session() as db:
        models = sorted(db.scalars(select(Extraction.model).where(Extraction.capture_id == last_id)))
    must(models == [e2e.REPLAY_GROQ_MODEL] * 2, f"Groq should stand in for a used-up Gemini, read by {models}")

    # 3. A draft waiting to be confirmed
    snap("home_draft", "/", expect=["has sent pictures and not confirmed them yet", "Finish confirming"])
    snap("home_draft_player", "/", by=rival, expect=["has sent pictures and not confirmed them yet"])
    must(f"/submit/{david_id}/confirm" not in pages[-1][3], "another player's draft should not be linked")
    snap("confirm_not_yours", f"/submit/{david_id}/confirm", by=rival, status=403,
         expect=["This upload belongs to another player."])
    snap("submit_draft", "/submit", expect=["You have pictures waiting to be checked", "of 318 readings left today"])
    snap("confirm_flagged", f"/submit/{david_id}/confirm",
         expect=["2 of 2 flagged cells to confirm", "The two readings differ", "100,244.00",
                 "Take profit", "Stop loss"])
    untouched, resolved, _ = e2e.confirmation_form(david_id, e2e.truth_for(sample.DAVID_ORDERS, monday))
    snap("confirm_unconfirmed", f"/submit/{david_id}/confirm", method="post", status=400, data=untouched,
         expect=["Not saved yet."])
    bad = dict(resolved)
    bad[next(k for k in bad if k.endswith(".qty"))] = "abc"
    bad["n0.symbol"] = "NVDA"
    snap("confirm_bad_cells", f"/submit/{david_id}/confirm", method="post", status=400, data=bad,
         expect=["Enter a number like 1234.50.", "Required."])
    gap = dict(resolved, end_equity="100300.00")
    gap["end_equity.ok"] = "1"
    snap("confirm_gap", f"/submit/{david_id}/confirm", method="post", data=gap,
         expect=["Reconciliation gap of", "Save anyway", "all 3 flagged cells confirmed"])  # the typed equity differs from the capture
    done = client.post(f"/submit/{david_id}/confirm", data=resolved)
    assert done.status_code == 303, done.status_code
    snap("week_saved", done.headers["location"],
         expect=["{p1}'s return so far is on the scoreboard.", "It is decided once {p2} confirms too."])

    # 3b. A player's own key: checked, stored encrypted, never shown again
    snap("keys_empty", "/keys", by=rival, expect=["Your keys", "Why a key of your own", "Gemini", "Groq",
                                                   "Check and save", "console.groq.com",
                                                   "The server has no Gemini model set"])
    snap("keys_refused", "/keys/groq", method="post", status=400, by=rival, data={"key": "not-a-real-key"},
         expect=["Groq did not accept this key."])
    snap("keys_blank", "/keys/gemini", method="post", status=400, by=rival, data={"key": "   "},
         expect=["Paste your Gemini key."])
    saved_key = rival.post("/keys/groq", data={"key": f"  {OWN_KEY}  "})
    must(saved_key.status_code == 303 and saved_key.headers["location"] == "/keys?saved=groq", "a good key should save")
    snap("keys_saved", "/keys?saved=groq", by=rival, expect=["Your Groq key is saved.", "Groq key saved",
                                                              "Replace key", "Remove my Groq key"])
    must(OWN_KEY not in pages[-1][3], "a saved key must never be shown again")
    with new_session() as db:
        stored_secret = db.scalar(select(PlayerKey.secret).where(PlayerKey.player_id == second.id))
    must(OWN_KEY not in stored_secret and keys.decrypt(get_settings(), stored_secret) == OWN_KEY,
         "the key should be stored encrypted, and only the server's secret should open it")
    snap("admin_own_key", "/admin/players", expect=["own key: Groq", "Nothing yet. Players send it from You, Feedback.",
                                            "Kept here, not emailed"])
    must(OWN_KEY not in pages[-1][3], "the admin must not see a player's key")
    must("Groq key saved" not in client.get("/keys").text, "a key belongs to the player who saved it")

    # 3a'. Alerts: the tap that turns them on (app.js), the four choices, saved for the player
    snap("alerts", "/alerts", by=rival, expect=["Alerts", "This device", "Turn on alerts", "Which alerts",
                                                 "Week closing soon", "You were overtaken", "Someone submitted",
                                                 "Week results", "No device of yours takes alerts yet"])
    must(pages[-1][3].count('type="checkbox" name="on"') == 6 and "Send a test alert" not in pages[-1][3],
         "the Alerts page should offer six alerts, and no test before a device takes them")
    chose = rival.post("/alerts", data={"on": ["closing", "results"]})
    must(chose.status_code == 303, f"saving alerts answered {chose.status_code}")
    snap("alerts_saved", chose.headers["location"], by=rival, expect=["Your choices are saved."])
    must(pages[-1][3].count(" checked>") == 2, "two alerts chosen should show two ticks")

    # 3b'. Appearance: kept on the device in cookies; each theme, accent and text size on a real page
    snap("appearance", "/appearance", by=rival, expect=["Appearance", "Preview", "Ready-made looks", "Style", "Clean", "LARP",
                                                         "Glass", "Theme", "Graphite", "Pure black", "Light",
                                                         "Match phone", "Accent colour", "Ocean", "Violet", "Emerald",
                                                         "Teal", "Sky", "Amber", "Coral", "Rose", "More choices",
                                                         "Text size", "Standard", "Larger", "Motion", "Less motion",
                                                         "Reset to default", "For this device only", "Midnight", "Espresso", "Sand",
                                                         "Two-tone", "Solid", "Indigo", "Crimson", "Olive", "How to change it on a phone"])
    must('data-theme="dark" data-accent="blue" data-text="standard" data-motion="system"' in pages[-1][3],
         "with no choice made, a page should be Graphite and blue at the standard size, following the phone's motion")
    chosen = rival.post("/appearance", data={"theme": "light", "accent": "green", "text": "larger", "motion": "reduced"})
    must(chosen.status_code == 303, f"saving appearance answered {chosen.status_code}")
    snap("appearance_saved", chosen.headers["location"], by=rival, expect=["Saved on this device."])
    must('data-theme="light" data-accent="green" data-text="larger" data-motion="reduced"' in pages[-1][3]
         and '<meta name="theme-color" content="#ECEEF2">' in pages[-1][3],
         "the choice should reach the page before it paints, status bar colour included")
    snap("home_light", "/", by=rival, expect=["Season standings"])
    must('data-theme="light" data-accent="green"' in pages[-1][3], "the choice should hold on every page")
    snap("settings_light", "/settings", by=rival, expect=["Light, Emerald, Larger text"])
    rival.post("/appearance", data={"theme": "black", "accent": "violet", "text": "large"})
    snap("home_black", "/", by=rival, expect=["Season standings"])
    must('data-theme="black" data-accent="violet" data-text="large"' in pages[-1][3]
         and '<meta name="theme-color" content="#000000">' in pages[-1][3]
         and 'content="black-translucent"' in pages[-1][3], "Pure black should reach the status bar too")
    rival.post("/appearance", data={"theme": "sand", "accent": "crimson", "icons": "duo"})
    snap("home_sand", "/", by=rival, expect=["Season standings"])
    must('data-theme="light" data-accent="crimson"' in pages[-1][3] and 'data-tint="sand" data-icons="duo"' in pages[-1][3]
         and '<meta name="theme-color" content="#F5EEE2">' in pages[-1][3], "a tinted theme is light underneath and colours the status bar")
    rival.post("/appearance", data={"icons": "auto"})
    must('data-theme="dark" data-accent="blue"' in client.get("/").text, "the choice belongs to the device that made it")
    rival.post("/appearance", data={"theme": "dark", "accent": "blue", "text": "standard", "motion": "system"})

    # 3b''. The home-screen widget: a read-only key, shown once, that opens /widget.json and nothing else
    snap("widget_empty", "/widget", by=rival, expect=["Home-screen widget", "What it shows", "Make a widget key"])
    # One tap from the app: the key goes into an intent link for the app's package, not into a page
    pairing = "w" * 32
    snap("widget_connect", f"/widget?app={pairing}", by=rival, expect=["Connect the widget on this phone"])
    handed = rival.post("/widget/connect", data={"word": pairing}, follow_redirects=False)
    link = handed.headers.get("location", "")
    must(handed.status_code == 303 and link.startswith("intent://widget-key#Intent;scheme=tradebattle;")
         and ";package=com.tradebattle.app;" in link, "connect should hand the key to the app on this phone")
    handed_key = re.search(r";S\.key=(tbw_[\w-]+);", link).group(1)
    must(TestClient(web.app).get("/widget.json", headers={"Authorization": f"Bearer {handed_key}"}).status_code == 200,
         "a key handed to the app should read this week")
    snap("widget_connected", "/widget?connected=1", by=rival, expect=["is connected", "Make a new key"])
    snap("widget_connect_failed", "/widget?connect=failed", by=rival, expect=["did not open"])
    snap("widget_key_made", "/widget/key", method="post", by=rival,
         expect=["Your new widget key", "shown only this once", "Make a new key", "not used yet"])
    widget_key = re.search(r'value="(tbw_[\w-]+)" readonly', pages[-1][3]).group(1)
    reader = TestClient(web.app, follow_redirects=False)  # the widget: no sign-in cookie
    read = reader.get("/widget.json", headers={"Authorization": f"Bearer {widget_key}"})
    must(read.status_code == 200 and [p["name"] for p in read.json()["players"]] == [p1, p2],
         f"a widget key should read this week (answered {read.status_code})")
    must([p["you"] for p in read.json()["players"]] == [False, True], "the widget should know whose key it is")
    must(reader.get("/").status_code == 303, "a widget key must not sign anyone in")
    must(widget_key not in rival.get("/widget").text, "a widget key should be shown only once")
    snap("widget_key_saved", "/widget", by=rival, expect=["last read", "Remove my widget key"])
    # The iPhone widget: a Scriptable script with a new key written in, shown once
    iphone = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"}
    snap("widget_iphone", "/widget", by=rival, headers=iphone, expect=["Scriptable", "Make the iPhone widget"])
    snap("widget_iphone_script", "/widget/iphone", method="post", by=rival, headers=iphone,
         expect=["Your iPhone widget script", "Copy all of it", "shown only this once"])
    script_key = re.search(r"const KEY = &#34;(tbw_[\w-]+)&#34;", pages[-1][3]).group(1)
    must(reader.get("/widget.json", headers={"Authorization": f"Bearer {script_key}"}).status_code == 200,
         "the iPhone script's key should read this week")
    must(reader.get("/widget.json", headers={"Authorization": f"Bearer {widget_key}"}).status_code == 401,
         "the iPhone script's key should replace the earlier one")
    must(script_key not in rival.get("/widget").text, "the iPhone script should be shown only once")
    must(rival.post("/widget/key/remove").headers["location"] == "/widget?removed=1", "removing a key goes back")
    snap("widget_removed", "/widget?removed=1", by=rival, expect=["Your widget key is removed."])
    must(reader.get("/widget.json", headers={"Authorization": f"Bearer {script_key}"}).status_code == 401,
         "a removed widget key should open nothing")
    with budget_spent():
        snap("submit_own_key", "/submit", by=rival, expect=["your own key too", "read on your own key"])

    # 3c. Feedback: the AI's read, the player's answer, the admin's inbox
    snap("feedback_empty", "/feedback?page=/history", by=rival,
         expect=["Tell us", "Something is broken", "Send feedback"])
    must('name="page" value="/history"' in pages[-1][3], "the feedback form should remember the page it came from")
    snap("feedback_blank", "/feedback", method="post", status=400, by=rival, data={"kind": "bug", "text": "  "},
         expect=["Write what you would like to tell us."])
    sent_fb = rival.post("/feedback", data={"kind": "bug", "text": "The history page <b>jumps</b> when I scroll.",
                                            "page": "/history"})
    must(sent_fb.status_code == 303 and sent_fb.headers["location"].startswith("/feedback?sent="),
         f"sending feedback redirected to {sent_fb.headers.get('location')}")
    fb_id = int(sent_fb.headers["location"].rsplit("=", 1)[1])
    for _ in range(100):
        with new_session() as db:
            row = db.get(Feedback, fb_id)
            if row.ai_state != "pending" and (row.emailed_at or row.email_error):  # the e-mail comes after the read
                break
        time.sleep(0.05)
    with new_session() as db:
        fb = db.get(Feedback, fb_id)
        must(fb.ai_state == "done" and fb.ai_model == e2e.REPLAY_MODEL, f"feedback read by {fb.ai_model}: {fb.ai_error}")
        must(fb.emailed_at is None and "not set up" in fb.email_error, "without Resend nothing should be emailed")
    snap("feedback_answered", f"/feedback?sent={fb_id}", by=rival,
         expect=["Thank you, it is sent.", "What you sent", "Something is broken",
                 "Fixture reply from the replay transport", "The history page <b>jumps</b> when I scroll."])
    must("&lt;b&gt;jumps&lt;/b&gt;" in pages[-1][3], "feedback text must be escaped, never markup")
    snap("admin_feedback", "/admin/players", expect=["1 to look at", "Fixture thinking from the replay transport",
                                             "Told {p2}:", "on /history", "Mark as seen to"])
    must(client.post(f"/admin/feedback/{fb_id}/handled").headers["location"] == f"/admin/players#feedback-{fb_id}",
         "marking feedback should return to it")
    snap("admin_feedback_handled", "/admin/players", expect=["0 to look at", "Mark as new"])
    snap("feedback_handled", "/feedback", by=rival, expect=["seen to"])
    refused_fb = rival.post(f"/admin/feedback/{fb_id}/handled")
    must(refused_fb.status_code == 403, "only the admin may handle feedback")
    with budget_spent():
        rival.post("/feedback", data={"kind": "idea", "text": "Dark mode for charts.", "page": ""})
        for _ in range(100):
            with new_session() as db:
                last_fb = db.scalar(select(Feedback).order_by(Feedback.id.desc()))
                if last_fb.ai_state != "pending":
                    break
            time.sleep(0.05)
        must(last_fb.ai_state == "failed" and "used up" in last_fb.ai_error, "a spent budget should skip the read")
    snap("feedback_unanswered", "/feedback", by=rival, expect=["No automatic answer this time; it was still passed on."])

    # 4. One player confirmed
    snap("home_one", "/", expect=["Waiting for {p2}", "Win rate"])
    snap("week_one", f"/week/{monday}", expect=["Reconciled.", "1 with hand-entered values", "Buy", "Market",
                                               "Note from {p1}: sample week from scripts/e2e_sample.py"])
    snap("history_one", "/history")

    # 5. Both confirmed. The second player shares the captures from the phone's share sheet.
    shared_files = [("files", (name, e2e.png(image), "image/png")) for name, image, _, _ in rival_samples]
    sent = rival.post("/share", files=shared_files)
    must(sent.status_code == 303 and sent.headers["location"] == "/submit", "sharing should land on the Submit page")
    snap("submit_shared", "/submit", by=rival, expect=["Shared from your phone", rival_samples[0][0], "KB",
                                                        "Remove them", "More pictures (optional)"])
    must('name="use_shared" value="1"' in pages[-1][3], "the form should send the shared files along")
    rival.post("/share/clear")
    must("Shared from your phone" not in rival.get("/submit").text, "Remove them should drop the shared files")
    must("Shared from your phone" not in client.get("/submit").text, "shared files belong to the device that shared")
    rival.post("/share", files=shared_files)
    snap("submit_shared_refused", "/submit", method="post", status=400, by=rival,
         data={"week_start": str(monday), "end_equity": "abc", "use_shared": "1"},
         expect=["Enter your equity", "Shared from your phone"])
    posted = rival.post("/submit", data={"week_start": str(monday), "end_equity": sample.RIVAL_END_EQUITY,
                                         "notes": "", "use_shared": "1"})
    must(posted.status_code == 303, f"submitting shared files answered {posted.status_code}")
    rival_id = int(posted.headers["location"].split("/")[2])
    e2e.wait_for_reading(rival, rival_id)
    must("Shared from your phone" not in rival.get("/submit").text, "an upload should use up the shared files")
    expired = rival.post("/submit", data={"week_start": str(monday), "end_equity": "100", "use_shared": "1"})
    must(expired.status_code == 400 and "no longer here" in expired.text, "shared files that are gone should be said")
    _, resolved, _ = e2e.confirmation_form(rival_id, e2e.truth_for(sample.RIVAL_ORDERS, monday))
    snap("confirm_clean", f"/submit/{rival_id}/confirm", by=rival,
         expect=["every cell read cleanly", "Both readings agree on every cell."])
    # Day by day: the first upload is saved without equity, so the week has trades but no return yet.
    day_one = dict(resolved, end_equity="")
    day_one.pop("end_equity.ok", None)
    saved_day = rival.post(f"/submit/{rival_id}/confirm", data=day_one)
    must(saved_day.status_code == 303, f"saving a day without equity answered {saved_day.status_code}")
    snap("week_saved_day", saved_day.headers["location"], by=rival,
         expect=["is saved for {p2}", "so far this week", "The return comes with the first equity", "See the days",
                 "1 day saved. The return comes with the first equity."])
    snap("home_day_saved", "/", by=rival, expect=["trades in", "1 day saved", "The return comes with a day saved",
                                                  "Submit a day", "Closed P&L so far", "Waiting for {p2}"])
    snap("submit_day_saved", "/submit", by=rival, expect=["Add to the week", "Start the week over instead"])
    must("Last upload of the week" not in pages[-1][3], "the Submit page no longer asks for the week's equity")
    snap("days_day_saved", f"/days?player={second.id}", by=rival, expect=["{p2}'s days", "Submitted", "day taken from when it was sent"])
    # Day two: the same screenshots again, now with the week's equity. Nothing is counted twice.
    day_two = e2e.upload(rival, second, monday, rival_samples, sample.RIVAL_END_EQUITY)
    must(day_two == rival_id, "a second day should join the same week")
    snap("confirm_day_two", f"/submit/{rival_id}/confirm", by=rival,
         expect=["Check ", "1 earlier upload already saved", "already saved on an earlier day",
                 "Equity now", "Discard this upload", "No filled orders were read",
                 "Starting balance"])  # day one was saved without an equity, so the start is still open
    _, resolved, _ = e2e.confirmation_form(rival_id, {})
    saved = rival.post(f"/submit/{rival_id}/confirm", data=resolved)
    if saved.status_code != 303:
        raise SystemExit(f"{variant}: confirming {p2} answered {saved.status_code}: {visible_text(saved.text)[:1500]}")
    snap("home_both", "/", expect=["{p1} leads by 0.53 percentage points", "Leading"])  # no W1/L1 while it runs
    snap("week_saved_last", saved.headers["location"], by=rival,
         expect=["{p2}'s return so far is on the scoreboard."])
    snap("week_both", f"/week/{monday}", expect=["Generate review", "no hand-entered values"])
    with new_session() as db:
        week_id = services.load_context(db).current.id

    def wait_written(key) -> None:
        deadline = time.monotonic() + 120
        while jobs.writing_since(key) is not None:
            if time.monotonic() > deadline:
                raise SystemExit(f"{variant}: writing {key} never finished")
            time.sleep(0.1)

    with jobs._lock:
        jobs._writing[("review", week_id)] = time.monotonic() - 7
    snap("week_review_writing", f"/week/{monday}", expect=["Writing the review", "Started 7 seconds ago"])
    with jobs._lock:
        jobs._writing.pop(("review", week_id))
    with budget_spent():
        client.post(f"/week/{monday}/review")
        snap("week_review_error", f"/week/{monday}",
             expect=["The review is unavailable. Today's model budget is used up. It resets at", "Try again"])
    client.post(f"/week/{monday}/review")
    wait_written(("review", week_id))
    snap("week_review", f"/week/{monday}", expect=["Generated review", "Regenerate"])
    snap("history_both", "/history", expect=["reconciled", "{p1} leads"])

    # 5b. The picture memory, and correcting a saved order (undone again, so the week stays as it was)
    with new_session() as db:
        orders = list(db.scalars(select(Trade).where(Trade.player_id == first.id).order_by(Trade.id)))
        order = next(t for t in orders if t.capture_id and t.entry_price is not None)
        shot = db.scalar(select(StoredPicture).where(StoredPicture.player_id == first.id, StoredPicture.facts.is_not(None)))
        db.add(StoredPicture(player_id=first.id, sha256="0" * 64, kind="image", stored_path=shot.stored_path, filename="IMG_2041.PNG",
                             size=shot.size, width=shot.width, height=shot.height, day=monday, facts=shot.facts, words="aside",
                             sent=1, events=[{"what": "sent", "at": "2026-01-05T10:00:00+00:00", "day": str(monday)},
                                             {"what": "aside", "at": "2026-01-05T10:05:00+00:00"}]))
        db.commit()
        aside = db.scalar(select(StoredPicture.id).where(StoredPicture.sha256 == "0" * 64))
    snap("pictures", "/pictures", expect=["Your pictures", "every one you ever sent", "Set aside", "The day"])
    snap("pictures_none_match", "/pictures?q=no-such-picture&state=aside", expect=["No picture matches that.", "0 pictures"])
    snap("pictures_theirs", f"/pictures?player={first.id}", by=rival, expect=["{p1}'s pictures", "behind saved days"])
    snap("picture", f"/pictures/{shot.id}", expect=["What is on it", "Saved orders on it", "What happened to it", "Your note"])
    snap("picture_theirs", f"/pictures/{shot.id}", by=rival, expect=["What is on it"])
    snap("picture_aside", f"/pictures/{aside}?note=1", expect=["Use it for a day", "Delete it for good", "Your note is saved"])
    snap("picture_not_yours", f"/pictures/{aside}", by=rival, status=403, expect=["Only its player can see this picture"])
    snap("picture_missing", "/pictures/999999", status=404, expect=["That picture does not exist."])
    snap("submit_reuse", f"/submit?use={aside}&day={monday}", expect=["From your pictures", "1 picture set aside"])
    snap("order", f"/orders/{order.id}", expect=["The order", "Correct it", "In these pictures", "Remove this order"])
    snap("order_theirs", f"/orders/{order.id}", by=rival, expect=["Only {p1} can correct this order"])
    snap("order_new", f"/orders/new?player={first.id}&day={monday}", expect=["Add an order", "typed in by hand"])
    form = edits.shown(order)
    snap("order_refused", f"/orders/{order.id}", method="post", status=400, data=form | {"qty": "two", "symbol": ""},
         expect=["Not saved.", "Enter a number like 1234.50.", "Required."])
    changed = client.post(f"/orders/{order.id}", data=form | {"commission": "3.21", "order_id": "corrected-1"})
    snap("order_changed", changed.headers["location"], expect=["The week was checked again with it.", "became", "3.21", "Undo"])
    snap("changes", f"/changes?player={first.id}&week={monday}", expect=["Edited", "Commission", "became", "Undo"])
    with new_session() as db:
        line = db.scalar(select(TradeChange.id).where(TradeChange.trade_id == order.id))
    undone = client.post(f"/changes/{line}/undo")
    snap("changes_undone", undone.headers["location"], expect=["The order is as it was before.", "undone"])
    snap("changes_theirs", f"/changes?player={first.id}&week={monday}", by=rival, expect=["Edited", "You cannot undo anything here"])
    snap("changes_empty", f"/changes?player={second.id}&week={monday}", by=rival, expect=["Nothing was changed after it was saved."])
    snap("days_changes", f"/days?player={first.id}", expect=["1 change after saving", "Add an order by hand"])
    snap("days_problem", f"/days?player={first.id}&problem=number", expect=["greater than 0."])

    # 5a. The Challenge pages, on the trades just saved
    snap("challenges_empty", "/challenges", expect=["Start a challenge", "Casual", "Professional"])
    snap("challenges_ready", "/challenges", expect=["What suits how you trade"] if len(david_samples) > 9 else [])
    snap("firms", "/challenges/firms", expect=["Prop firms", "Discover", "No time limit", "Show all", "by name only"])
    snap("firms_none", "/challenges/firms?q=no-such-firm", expect=["No firm on file matches that."])
    snap("firms_futures", "/challenges/firms?market=futures&type=One+step&sort=fee", expect=["Lowest entry cost", "Clear", "How it is ranked"])
    snap("firms_words", "/challenges/firms?q=no+time+limit+50k", expect=["No time limit", "Clear"])
    snap("firms_rule", "/challenges/firms?q=bots", expect=["Not allowed"])
    snap("firms_keys", "/challenges/firms?k=news&k=weekend&k=anytime&by=easy&size=100000&all=1", expect=["Easiest requirements", "by luck"])
    for by in ("free", "real", "strict", "pay", "value", "quick", "best", "worst", "name"):
        snap(f"firms_{by}", f"/challenges/firms?by={by}", expect=["Prop firms"])
    for firm in rulebook.firms().values():
        snap(f"firm_{firm.id}", f"/challenges/firms/{firm.id}", expect=["Rulebook", "Where this comes from"])
    snap("compare_empty", "/challenges/compare", expect=["Choose a plan above to begin."])
    snap("compare", "/challenges/compare?pick=topstep&pick=ftmo&pick=apex&pick=the5ers", expect=["Maximum loss", "Payout"])
    snap("fit", "/challenges/fit", expect=["How you trade"])
    snap("fit_worst", "/challenges/fit?show=worst", expect=["How you trade"])
    snap("casual", "/challenges/casual", by=rival, expect=["Casual challenge", "Count trades from"])
    snap("casual_refused", "/challenges/casual", method="post", status=400, by=rival,
         data={"preset": "own", "size": "50000", "target": "lots", "max_loss": "8"}, expect=["The profit target must be a number"])
    easy = rival.post("/challenges/casual", data={"preset": "easy", "size": "50000", "when": "all"})
    snap("challenge_casual", easy.headers["location"], by=rival, expect=["Casual rules", "To pass", "Limits"])
    began = client.post("/challenges/start", data={"firm": "topstep", "program": "combine", "size": "50000", "when": "week", "scaled": "1"})
    must(began.status_code == 303, f"following a firm answered {began.status_code}")
    snap("challenge_pro", began.headers["location"], expect=["Trading Combine", "Target", "How it is counted", "An estimate"])
    snap("challenge_theirs", began.headers["location"].split("?")[0], by=rival, expect=["Trading Combine", "{p1}"])
    snap("challenge_missing", "/challenges/99999", status=404, expect=["That challenge does not exist."])
    snap("challenges_running", "/challenges", expect=["running", "Start another"])
    snap("challenge_refused", "/challenges/start", method="post", status=400, expect=["Not started"],
         data={"firm": "topstep", "program": "combine", "size": "50000", "when": "date", "day": "soon"})
    snap("home_challenge", "/", expect=["Topstep"])
    snap("profile", "/profile/1", expect=["Milestones", "Records", "Every challenge"])
    snap("profile_theirs", f"/profile/{second.id}", expect=["Milestones", "{p2}"])

    # 5a'. The desk: a board of widgets in every style. LARP adds a strip, a command line and a pane on every page
    snap("desk_glass", "/desk", expect=["Standings", "Weekly goal", "Equity curve", "Blotter", "Statistics", "Last trade", "Edit"])
    snap("desk_edit", "/desk?edit=1", expect=["Done", "Add a widget", "Ready boards", "Options", "All as terminals"])
    for layout, words in (("review", ["Day map", "By symbol", "P&L by time", "Closed trades", "Latest pictures"]),
                          ("risk", ["Risk limits", "Position size", "Firms for you"]), ("monitor", ["Connection", "Execution log"])):
        client.post("/desk/board", data={"do": "layout", "layout": layout})
        snap(f"desk_ready_{layout}", "/desk", expect=words)
    client.post("/desk/board", data={"do": "looks", "look": "term"})
    snap("desk_terminals", "/desk", expect=["exit 0"])
    client.post("/desk/board", data={"do": "layout", "layout": "desk"})
    client.post("/appearance", data={"style": "larp"})
    snap("desk", "/desk", expect=["Blotter", "Positions", "Risk limits", "Market feed", "SIM", "Sessions", "Statistics",
                                  "P&L by time", "Execution log", "Calendar", "System", "Edit"])
    snap("desk_edit_larp", "/desk?edit=1", expect=["Done", "Add a widget"])
    for typed in ("help", "pos", "fills 40", "trips", "pnl", "stats", "risk", "board", "firm topstep", "find a", "clock", "cal",
                  "log 40", "sys", "nonsense"):
        snap(f"desk_{typed.split()[0]}", f"/desk?q={typed.replace(' ', '+')}", expect=[typed, "Blotter"])
    for state, path, words in (("home", "/", "Battle tape"), ("submit", "/submit", "Execution log"), ("challenges", "/challenges", "Risk limits"),
                               ("history", "/history", "Battle tape"), ("settings", "/settings", "System"),
                               ("pictures", "/pictures", "Execution log"), ("appearance", "/appearance", "Preview"),
                               ("firm", "/challenges/firms/topstep", "Calendar"), ("profile", "/profile/1", "Milestones")):
        snap(f"larp_{state}", path, expect=[words, "Command line"])
    for name, look in (("amber", {"term": "amber", "frame": "boxes", "screen": "scan"}), ("green", {"term": "green", "frame": "rules", "screen": "plain"})):
        client.post("/appearance", data=look)
        snap(f"desk_{name}", "/desk", expect=["Blotter"])
    client.post("/appearance", data={"term": "slate", "frame": "panes", "screen": "grid"})
    for number in range(1, 12):
        client.post("/desk/board", data={"do": "remove", "id": str(number)})
    snap("desk_empty", "/desk", expect=["Nothing here yet", "Add widgets"])
    client.post("/desk/board", data={"do": "layout", "layout": "overview"})
    snap("desk_new_player", "/desk", by=rival, expect=["Standings", "Blotter"])
    client.post("/appearance", data={"style": "glass"})

    # 5b. The trade breakdown and its deep read
    bd = f"/week/{monday}/breakdown"
    services.now = lambda: friday_close - timedelta(days=2, hours=3)
    snap("week_breakdown_not_yet", f"/week/{monday}", expect=["Breakdown opens Friday at the market close"])
    snap("breakdown_locked", bd, expect=["Opens when the market closes on Friday", "(16:00 in New York), in 2d 03h",
                                         "Until then the week page has the live scores"])
    snap("breakdown_locked_season", f"{bd}/season", expect=["Opens when the market closes on Friday"])
    locked = client.post(f"{bd}/insight")
    assert locked.status_code == 303 and jobs.writing_since((week_id, "week")) is None, "a locked breakdown was written"
    redirect = client.get("/breakdown")
    assert redirect.headers["location"] == bd, redirect.headers["location"]  # nothing earlier is open yet
    services.now = lambda: friday_close + timedelta(hours=20)
    snap("week_with_breakdown_link", f"/week/{monday}", expect=["Trade breakdown"])
    snap("breakdown", bd, expect=["Write the deep breakdown", "Round trips", "What the numbers show",
                                  "Swing trading", "biggest loss", "Not enough data: 1 closed trip",
                                  "No stop order or stop-loss level appears in the pictures",
                                  "Planned risk", "Trips with a stop", "no stop seen", "R is net divided by that risk"])
    snap("breakdown_season", f"{bd}/season", expect=["Season so far", "Write the deep breakdown", "1 week confirmed"])
    key = (week_id, "week")

    with jobs._lock:
        jobs._writing[key] = time.monotonic() - 12
    snap("breakdown_writing", bd, expect=["Writing the deep breakdown", "Started 12 seconds ago", "refreshes by itself"])
    with jobs._lock:
        jobs._writing.pop(key)
    with budget_spent():
        refused = client.post(f"{bd}/insight")
        if refused.headers.get("location") != f"{bd}#insight":
            raise SystemExit(f"{variant}: a refused deep breakdown redirected to {refused.headers.get('location')}")
        snap("breakdown_insight_error", bd,
             expect=["The deep breakdown is unavailable. Today's model budget is used up. It resets at", "Try again"])
    written = client.post(f"{bd}/insight")
    if written.headers.get("location") != f"{bd}#insight":
        raise SystemExit(f"{variant}: writing the deep breakdown redirected to {written.headers.get('location')}")
    wait_written(key)
    snap("breakdown_insight", bd, expect=["Fixture comparison from the replay transport.", "Trade by trade",
                                          "Not enough data", "Watch next", "Not investment advice", "Regenerate",
                                          "T1 MSFT long"])
    client.cookies.set("tb-report", ".".join(web.REPORT_PARTS))  # the same page with everything unfolded
    snap("breakdown_all", bd, expect=["Key figures", "Everything", "More to compare", "The full read"])
    assert 'data-part="grades" open' in pages[-1][3] and 'data-part="size" checked' in pages[-1][3]
    client.cookies.delete("tb-report")
    with new_session() as db:
        stored = db.scalar(select(Insight).order_by(Insight.id.desc()))
        stored.input_hash = "0" * 64
        db.commit()
    snap("breakdown_insight_stale", bd, expect=["the trades changed after this was written"])

    # 6. A season ten weeks in: level, gap, missed and late weeks, a huge return
    with new_session() as db:
        season = db.scalar(select(Season))
        season.started_on = monday - timedelta(weeks=9)
        db.commit()
        ctx = services.load_context(db)
        big = Decimal("1234567.89") if long_names else Decimal("104210.55")
        plan = {  # week index -> (player 1 end equity, player 2 end equity); None = no submission
            0: ("101250.00", "99120.40"), 1: ("100980.10", "101900.00"), 2: ("102400.00", None),
            3: (None, None), 4: ("102400.00", "101900.00"), 5: ("99800.25", "103300.75"),
            6: (big, "103010.00"), 7: ("104000.00", "102500.00"), 8: ("100000.00", None),
        }
        now = datetime.now(timezone.utc)
        for index, week in enumerate(ctx.weeks[:-1]):
            for player, end in zip(ctx.players, plan[index]):
                if end is None:
                    continue
                reconciled = not (index == 5 and player.id == ctx.players[0].id)
                db.add(Submission(
                    player_id=player.id, week_id=week.id, end_equity=Decimal(end), notes="",
                    submitted_at=now, confirmed_at=now, reconciled=reconciled,
                    reconcile_gap=Decimal("0") if reconciled else Decimal("-212.40"),
                    checks={"reconciliation": {
                        "closed_pnl": "0", "opening_commission": "0", "expected_change": "0",
                        "equity_change": "0", "gap": "0" if reconciled else "-212.40", "ok": reconciled,
                    }, "equity": {"status": "verified", "message": "Matches the Account Summary capture."}},
                ))
        db.commit()
        weeks = [w.week_start for w in ctx.weeks]
    # The four-figure week (long names) is followed by a crash, so the streaks differ. This week is
    # still open: it has a leader but adds nothing to a streak until it closes.
    streak = "L1" if long_names else "W2"
    snap("season_home", "/", expect=["is still open for late days until Sunday", "{p2} has not finished it", streak])
    snap("season_history", "/history", expect=["10 weeks", "level", "gap 212.40", "waiting", "incomplete"])
    snap("season_week_level", f"/week/{weeks[4]}", expect=["Level: no winner"])
    snap("season_week_gap", f"/week/{weeks[5]}", expect=["{p2} won by", "Week winner", "212.40 unexplained"])
    snap("season_week_missed", f"/week/{weeks[2]}",
         expect=["No result: {p2} did not submit", "did not submit this week", "No review: not every player"])
    snap("season_week_nobody", f"/week/{weeks[3]}", expect=["No result: {p1} and {p2} did not submit"])
    snap("season_week_big", f"/week/{weeks[6]}", expect=["{p1} won by"])
    snap("season_week_late", f"/week/{weeks[8]}", expect=["Waiting for {p2}"])
    snap("season_submit_late", f"/submit?player={second.id}&week={weeks[8]}", expect=["late, open until Sunday"])
    snap("season_days_late", f"/days?week={weeks[8]}&player={second.id}", expect=["open for late uploads", "Missing"])
    snap("season_days_closed", f"/days?week={weeks[2]}&player={second.id}", expect=["closed", "Missed, closed"])
    snap("season_breakdown_no_trips", f"/week/{weeks[4]}/breakdown",
         expect=["No position was closed this week", "Available once there is a closed trade this week.",
                 "Performance, Risk and Execution appear with the first closed position this week"])
    snap("season_breakdown_nobody", f"/week/{weeks[3]}/breakdown/season",
         expect=["Season to week 4", "No position was closed this season yet"])

    # 7. The read test result on the Status page, and form addresses opened with GET
    web._model_test.update(at=time.monotonic(), check=doctor.Check(
        "Model read test", doctor.FAIL, "The model answered, but 1 of 3 rows did not match the test image.",
        "Check GEMINI_MODEL."))
    snap("status_read_test", "/status", expect=["Failed", "just now", "Fix: Check GEMINI_MODEL."])
    for path, target in (
        ("/status/model-test", "/status"), (f"/week/{monday}/review", f"/week/{monday}#review"),
        (f"/week/{monday}/breakdown/insight", f"/week/{monday}/breakdown#insight"),
        (f"/week/{monday}/breakdown/season/insight", f"/week/{monday}/breakdown/season#insight"),
        ("/breakdown", f"/week/{weeks[-1]}/breakdown"),
    ):
        response = client.get(path)
        if response.status_code != 303 or response.headers.get("location") != target:
            raise SystemExit(f"{variant}: GET {path} should redirect to {target}")

    # 8. The admin page adds a player, who takes part from this week. One more player left
    #    before the season. The late notice for week 9 still names only {p2}.
    third_name = "Bartholomew" if long_names else "Cleo"
    snap("admin", "/admin/players", expect=["Players", "(you, the admin)", "Plays from week 1", "passcode set",
                                    "1 device signed in", "Add a player"])
    snap("admin_player", "/admin/players", by=rival, status=403, expect=["Only the admin can open this page."])
    must(rival.post("/admin/players", data={"name": "Mallory"}).status_code == 403, "a player should not add players")
    client.post("/admin/players", data={"name": "  "})
    snap("admin_name_missing", "/admin/players", expect=["Type a name."])
    client.post("/admin/players", data={"name": p2.upper()})
    snap("admin_name_taken", "/admin/players", expect=[f"There is already a player called {p2}."])
    added = client.post("/admin/players", data={"name": third_name})
    must(added.status_code == 303 and added.headers["location"] == "/admin/players", "adding a player should go back to /admin")
    snap("admin_added", "/admin/players", expect=[f"{third_name} is in the battle from this week.", f"{third_name}'s passcode:",
                                          "shown only this once", "http://testserver/install",
                                          "Plays from week 10", "0 devices signed in"])
    code = re.search(r'class="mono passcode">([a-z0-9-]+)<', pages[-1][3]).group(1)
    must(code not in client.get("/admin/players").text, "a passcode should be shown only once")
    with new_session() as db:
        third_id = db.scalar(select(Player.id).where(Player.name == third_name))
        gone_player = Player(name="Gone", accent_color="p4", start_equity=Decimal("100000"))
        db.add(gone_player)
        db.flush()
        db.add(Participant(battle_id=services.load_context(db).battle.id, player_id=gone_player.id, left_on=weeks[0]))
        auth.set_passcode(db, gone_player, GONE_CODE)
        db.commit()
    gone = TestClient(web.app, follow_redirects=False)
    refused = gone.post("/login", data={"passcode": GONE_CODE, "next": "/"})
    must(refused.status_code == 400 and auth.COOKIE not in gone.cookies, "a player who left should not sign in")
    third = TestClient(web.app, follow_redirects=False)
    sign_in(third, code)
    snap("three_home", "/", by=third, expect=["0 weeks won", "Waiting for " + third_name])
    must(f"Submit {third_name}" not in visible_text(pages[-1][3]), "the newcomer has no week 9 to submit")
    must("sb-grid is-versus" not in pages[-1][3], "three players should not get the two-player scoreboard")
    must('href="/admin/players"' not in pages[-1][3], "a player should not see the admin's pages")
    snap("three_settings", "/settings", by=third, expect=[third_name, "Signed in on this device"])
    snap("three_home_admin", "/", expect=["0 weeks won", "Waiting for " + third_name])
    snap("three_submit", "/submit", by=third, expect=["Submit a day", "Trading day"])
    must("late, open until Sunday" not in visible_text(pages[-1][3]), "the newcomer should only be offered this week")
    snap("three_days", "/days", expect=["Who has sent what", third_name])
    snap("three_history", "/history", by=third, expect=[third_name])
    web._status_cache["checks"] = None  # the checks are kept a minute; the players just changed
    snap("three_status", "/status", expect=[f"Players: {p1}, {p2}, {third_name}."])

    # 9. Rename, a new passcode, remove
    client.post(f"/admin/players/{third_id}/rename", data={"name": third_name + " Two"})
    snap("admin_renamed", "/admin/players", expect=[f"{third_name} is now called {third_name} Two."])
    client.post(f"/admin/players/{third_id}/rename", data={"name": third_name})
    client.post(f"/admin/players/{third_id}/passcode")
    snap("admin_new_passcode", "/admin/players", expect=[f"{third_name} has a new passcode.", "their devices are signed out"])
    new_code = re.search(r'class="mono passcode">([a-z0-9-]+)<', pages[-1][3]).group(1)
    must(third.get("/").status_code == 303, "a new passcode should sign the player's devices out")
    must(third.post("/login", data={"passcode": code, "next": "/"}).status_code == 400, "the old passcode should stop working")
    sign_in(third, new_code)
    client.post(f"/admin/players/{first.id}/passcode")
    snap("admin_own_passcode", "/admin/players", expect=["Your own passcode is ADMIN_PASSCODE on the server."])
    client.post(f"/admin/players/{first.id}/remove")
    snap("admin_remove_self", "/admin/players", expect=["The admin cannot be removed."])
    client.post(f"/admin/players/{third_id}/remove")
    snap("admin_removed", "/admin/players", expect=[f"{third_name} is out of the battle from week 10.", "Left: out from week 10"])
    must(third.get("/").status_code == 303, "a removed player should be signed out")
    must(third.post("/login", data={"passcode": new_code, "next": "/"}).status_code == 400,
         "a removed player should not sign in again")
    must(third_name not in visible_text(client.get("/").text), "a removed player should leave this week's scoreboard")

    # 9b. View only, then delete for good: Gone, who left in week 1
    with new_session() as db:
        gone_id = db.scalar(select(Player.id).where(Player.name == "Gone"))
    must(rival.post(f"/admin/players/{gone_id}/view-only").status_code == 403, "a player should not make anyone view only")
    client.post(f"/admin/players/{first.id}/view-only")
    snap("admin_view_only_self", "/admin/players", expect=["The admin runs the battle and cannot be view only."])
    client.post(f"/admin/players/{gone_id}/view-only")
    snap("admin_view_only", "/admin/players", expect=["Gone is view only: out of the battle from week",
                                              "View only: out of the battle from week", "Delete for good"])
    sign_in(gone, GONE_CODE)
    snap("view_only_home", "/", by=gone, expect=["{p1}", "{p2}"])
    must('href="/submit' not in pages[-1][3] and "/confirm" not in pages[-1][3],
         "someone view only should get no Submit tab and no submit or confirm links")
    snap("view_only_settings", "/settings", by=gone, expect=["Gone", "view only"])
    must('href="/keys"' not in pages[-1][3], "someone view only reads no trades, so needs no AI key")
    snap("view_only_submit", "/submit", by=gone, expect=["You are view only"])
    snap("view_only_history", "/history", by=gone, expect=["{p1}", "{p2}"])
    with new_session() as db:
        uploads_before = db.scalar(select(func.count()).select_from(Submission))
    must(gone.post("/submit", data={"player_id": str(gone_id), "week_start": weeks[-1].isoformat(),
                                    "end_equity": "100000"}).status_code != 303, "someone view only should not upload")
    with new_session() as db:
        must(db.scalar(select(func.count()).select_from(Submission)) == uploads_before, "a refused upload saves nothing")
    client.post(f"/admin/players/{gone_id}/stop-viewing")
    snap("admin_stop_viewing", "/admin/players", expect=["Gone can no longer sign in and is signed out."])
    must(gone.get("/").status_code == 303, "someone no longer view only should be signed out")
    must(rival.post(f"/admin/players/{gone_id}/delete", data={"confirm": "Gone"}).status_code == 403,
         "a player should not delete anyone")
    client.post(f"/admin/players/{gone_id}/delete", data={"confirm": "Gon"})
    snap("admin_delete_refused", "/admin/players", expect=["Nothing was deleted: type Gone to confirm."])
    client.post(f"/admin/players/{gone_id}/delete", data={"confirm": " gone "})
    snap("admin_deleted", "/admin/players", expect=["Gone is deleted for good, with 0 uploads."])
    must(f"/admin/players/{gone_id}/" not in pages[-1][3], "a deleted player should leave the admin's list")
    with new_session() as db:
        must(db.get(Player, gone_id) is None, "a deleted player should be gone from the database")

    # 9c. The weekly market: the vote over the page, both answers, an official week, and the admin's page
    voting_on = {"on": "1", "ballot": ["forex", "gold", "indices", "crypto", "stocks"], "opens": "-2", "opens_at": "00:00",
                 "closes": "0", "closes_at": "09:00", "ask": "must", "tie": "admin"}
    must(rival.post("/admin/market/options", data=voting_on).status_code == 403, "a player should not change the vote")
    client.post("/admin/market/options", data=voting_on)
    snap("admin_market", "/admin/market", expect=["Saved.", "This week and next", "How voting works", "A market of your own", "Symbols"])
    voted_week = str(weeks[-1] + timedelta(days=7))
    snap("control_vote_open", "/admin", expect=["Market of week", "Close it now", "Not yet"])
    snap("market_vote_asked", "/", by=rival, expect=["Which market counts?", "Only trades in it score that week.", "No preference"])
    snap("market_open", "/market", by=rival, expect=["Every market", "Still to vote", "Gold", "How it works"])
    must(rival.post("/market/vote", data={"week": voted_week, "market": "gold", "back": "/"}).status_code == 303, "a vote should be taken")
    snap("market_voted", "/", by=rival, expect=["You voted Gold"])
    must("vote-sheet" not in pages[-1][3], "someone who voted should not be asked again")
    client.post("/market/vote", data={"week": voted_week, "market": ""})
    snap("market_all_voted", "/market", expect=["Everyone has voted", "You have no preference"])
    client.post("/admin/market/own", data={"name": "Chip stocks", "symbols": "NVDA, AMD, MSFT"})  # so that part of the week is outside
    client.post("/admin/market/week", data={"week": str(weeks[-1]), "market": "stocks", "reason": "Only shares this week"})
    snap("admin_market_set", "/admin/market", expect=["counts Stocks", "Set by the admin", "Only shares this week"])
    snap("market_decided", "/market", by=rival, expect=["Stocks", "Only shares this week", "Changes by hand"])
    snap("market_home", "/", expect=["Stocks only"])
    snap("market_week", f"/week/{weeks[-1]}", expect=["Stocks only", "Outside Stocks, not scored"])
    snap("market_breakdown", f"/week/{weeks[-1]}/breakdown", expect=["Not in this report"])
    snap("market_history", "/history", expect=["Market", "Stocks"])
    snap("market_submit", "/submit", by=rival, expect=["This week counts Stocks"])
    client.post("/admin/market/week", data={"week": str(weeks[-1]), "market": "all", "reason": "Back to everything"})
    voted = {"week": voted_week, "from": "market"}
    client.post("/admin/market/close", data=voted)
    snap("admin_market_closed", "/admin/market", expect=["Closed"])
    client.post("/admin/market/options", data={**voting_on, "secret": "1", "rest": "1", "least": "2", "note": "Gold moves fast this week."})
    client.post("/admin/market/reopen", data={"week": voted_week, "day": voted_week, "at": "18:00", "reason": "Once more"})
    for name in ("Silver", "Natural gas and everything"[:24]):
        rival.post("/market/idea", data={"name": name})
    snap("market_secret", "/market", by=rival, expect=["What they chose shows when it closes.", "Gold moves fast this week.", "Suggested: Silver"])
    snap("admin_market_secret", "/admin/market", expect=["Vote for someone, or take a vote back", "Silver", "Secret until it closes"])
    with new_session() as db:  # back to before anyone voted, and the admin sends it
        for model in (MarketVote, MarketWeek):
            db.query(model).filter(model.week_start == date.fromisoformat(voted_week)).delete()
        db.commit()
    client.post("/admin/market/options", data={**voting_on, "by": "admin"})
    snap("control_vote_held", "/admin", expect=["Waits for you", "It goes out when you send it", "Send it now", "Pick when"])
    snap("market_held", "/market", by=rival, expect=["It opens when the admin sends it."])
    client.post("/admin/market/options", data={**voting_on, "on": ""})
    client.get("/admin/market")

    # 9d. The admin's own pages: the app, the weeks, one player and the record, and what a player sees of them
    this_week = str(weeks[-1])
    put = lambda what, **fields: client.post("/admin/set", data={"what": what, **fields})
    every_part = ["challenge", "reviews", "pictures", "desk", "feedback"]
    for path in ("/admin", "/admin/trades.csv", "/admin/weeks", "/admin/record", f"/admin/players/{second.id}"):
        must(rival.get(path).status_code == 403, f"a player should not open {path}")
    must(rival.post("/admin/set", data={"what": "open", "state": "closed"}).status_code == 403, "a player should not change the app")
    with new_session() as db:
        films.bring(db, services.now())  # what the first start of 2.0 does (app/launch.py)
        db.commit()
    snap("control", "/admin", expect=["TradeBattle 2.0", "Spectator", "Hide the Admin tab", "{p1}", "{p2}", "Feedback", "Readings left",
                                        "Start it now", "Pick when it starts", "Play another video", "Add your two songs", "Voting is off", "Open to players",
                                        "Message to everyone", "Parts players have", "In one upload", "Week 1 is", "What a win takes",
                                        "Season table goes by", "Picture readers", "Automatic alerts", "Clear all weeks"])
    for what in ("open", "message", "parts", "look", "names", "uploads", "limits", "late", "corrections", "first", "needs", "rank", "readers",
                 "breakdown", "alerts", "download", "clear"):
        snap(f"control_{what.replace('-', '_')}", f"/admin?open={what}", expect=["Admin"])
        must(f'<details class="ctl" id="{what}" open>' in pages[-1][3], f"{what} should be open on the Admin page")
    table = client.get("/admin/trades.csv")
    must(table.status_code == 200 and table.text.startswith("\ufeffplayer,week,closed,symbol"), "the table of trades should download")
    client.post("/admin/notice", data={"text": "Send your Friday by Sunday evening, please.", "tone": "warn"})
    snap("control_message_up", "/admin?open=message", expect=["The message is up until you take it down.", "Take it down"])
    snap("notice_home", "/", by=rival, expect=["Send your Friday by Sunday evening, please.", "Got it"])
    rival.post("/notice/seen", data={"notice": "1", "back": "/"})
    must("app-notice" not in rival.get("/").text, "a closed message should not come back")
    client.post("/admin/notice/end")
    put("parts", on=["pictures"])
    put("uploads", uploads="paused", uploads_note="Back on Monday.")
    snap("control_saved", "/admin?open=uploads", expect=["Saved. It applies from the next page anyone opens.", "1 of 5 on"])
    snap("submit_paused", "/submit", by=rival, expect=["Uploads are paused", "Back on Monday."])
    snap("part_off", "/challenges", by=rival, status=403, expect=["turned this part of the app off"])
    must('href="/challenges"' not in rival.get("/").text, "a part that is off should leave the tabs")
    put("parts", on=every_part)
    put("uploads", uploads="open", uploads_note="")
    put("look", style="", theme="", accent="", look_all="1")
    snap("appearance_fixed", "/appearance", by=rival, expect=["The admin chose one style, theme and accent for everyone."])
    put("look", style="", theme="", accent="")
    put("open", state="closed", closed_note="Back on Monday.")
    snap("closed", "/", by=rival, status=503, expect=["Back on Monday.", "Try again"])
    client.post("/admin/mode", data={"mode": "player"})
    snap("closed_as_player", "/", status=503, expect=["Back on Monday.", "Back to admin"])
    client.post("/admin/mode", data={"mode": "admin"})
    put("open", state="open", closed_note="")
    client.post("/admin/mode", data={"mode": "player"})
    snap("settings_as_player", "/settings", expect=["Player mode is on.", "Spectator"])
    snap("home_as_player", "/", expect=["Week"])
    must('href="/admin"' not in pages[-1][3], "a player's tabs have no Admin")
    client.post("/admin/mode", data={"mode": "spectator"})
    snap("control_spectator", "/admin", expect=["Spectator mode is on."])
    snap("home_spectator", "/", expect=["Week"])
    must('href="/submit"' not in pages[-1][3], "a spectator has nothing to submit")
    client.post("/admin/mode", data={"mode": "admin"})
    client.post("/admin/tab", data={"show": "0"})
    snap("control_tab_hidden", "/admin", expect=["Show the Admin tab", "The Admin tab is hidden."])
    snap("settings_tab_hidden", "/settings", expect=["Show the Admin tab"])
    client.post("/admin/tab", data={"show": "1"})
    client.post(f"/admin/players/{second.id}/rest", data={"rest": "1"})
    snap("admin_one_resting", f"/admin/players/{second.id}", expect=["They sit out", "Let them play again"])
    client.post(f"/admin/players/{second.id}/rest", data={"rest": "0"})
    client.get("/admin")
    snap("admin_weeks", "/admin/weeks", expect=["This week", "Leave it out of the scores", "Clear a player's week", "Send for them"])
    client.post("/admin/weeks/void", data={"week": this_week, "reason": "The markets were shut"})
    snap("admin_weeks_void", "/admin/weeks", expect=["Left out: The markets were shut", "Count it again"])
    snap("week_void", "/", by=rival, expect=["Does not count: The markets were shut"])
    snap("history_void", "/history", expect=["Does not count"])
    client.post("/admin/weeks/count", data={"week": this_week})
    client.get("/admin/weeks")
    last_week = str(weeks[-2])
    client.post("/admin/weeks/winner", data={"week": last_week, "player": second.id, "reason": "{first} used the wrong account".format(first=first.name)})
    snap("admin_weeks_winner", "/admin/weeks", expect=["{p2} won week", "You decided who won", "Go by the scores again", "Add or take points"])
    snap("week_named", f"/week/{last_week}", by=rival, expect=["won, the admin decided", "used the wrong account"])
    snap("history_named", "/history", by=rival, expect=["{p2}"])
    client.post("/admin/weeks/winner", data={"week": last_week, "player": ""})
    with new_session() as db:  # points count once there is a return to add them to
        last_week = str(db.scalar(select(func.max(Week.week_start)).join(Submission, Submission.week_id == Week.id).where(
            Submission.player_id == second.id, Submission.end_equity.is_not(None), Submission.confirmed_at.is_not(None), Week.week_start < weeks[-1])))
    client.post("/admin/weeks/points", data={"week": last_week, "player": second.id, "points": "-1.5", "reason": "Sent it three days late"})
    snap("admin_weeks_points", "/admin/weeks", expect=["points from you in week", "Sent it three days late"])
    snap("week_points", f"/week/{last_week}", by=rival, expect=["Sent it three days late"])
    client.post("/admin/weeks/points", data={"week": last_week, "player": second.id, "points": ""})
    client.get("/admin/weeks")
    put("needs", trades="50", days="5", missing="rest")
    snap("home_needs", "/", by=rival, expect=["To win the week", "of 50 trades"])
    put("needs", trades="0", days="0", missing="nobody")
    client.get("/admin")
    client.post(f"/admin/players/{second.id}/pause", data={"reason": "Wrong account this week"})
    snap("admin_one_player", f"/admin/players/{second.id}", expect=["{p2}", "Their uploads are paused: Wrong account this week", "Their weeks",
                                                                    "Let them send again", "Starting balance"])
    client.post(f"/admin/players/{second.id}/resume")
    client.post(f"/admin/players/{second.id}/parts", data={"on": ["desk", "vote"]})
    snap("admin_one_parts", f"/admin/players/{second.id}", expect=["What {p2} has", "sees it from the next page"])
    client.post(f"/admin/players/{second.id}/parts", data={"on": [*every_part, "vote"]})
    client.get("/admin/players")
    snap("admin_one_self", f"/admin/players/{first.id}", expect=["{p1}", "Their weeks"])
    snap("admin_record", "/admin/record", expect=["What you changed", "Undo", "does not count", "What happened lately", "admin pause"])

    # 9e. The films: the admin's desk for them, a short film as a card, the introduction over a new player's page
    with new_session() as db:
        number = {f.key: f.id for f in db.scalars(select(Film)) if f.key}
    must(rival.get("/admin/intro").status_code == 403, "a player should not open the films' desk")
    client.post(f"/admin/intro/{number['main']}/publish", data={"from": "admin", "day": str(services.today() + timedelta(days=2)), "at": "18:00"})
    snap("control_film_later", "/admin", expect=["Scheduled", "Another time", "Stop"])
    client.post(f"/admin/intro/{number['main']}/publish", data={"who": "new"})
    client.get("/admin/intro")
    snap("admin_intro", "/admin/intro", expect=["TradeBattle 2.0", "new accounts only", "The market vote", "Draft", "Start a film"])
    snap("admin_film", f"/admin/intro/{number['main']}", expect=["Who has seen it", "Recorded", "Words and scenes", "You: preview only"])
    snap("admin_film_draft", f"/admin/intro/{number['market-vote']}", expect=["Put it up", "Delete this film"])
    snap("films", "/films", by=rival, expect=["TradeBattle 2.0"])
    snap("film", f"/films/{number['main']}", by=rival, expect=["Read it instead", "Play"])
    client.post(f"/admin/intro/{number['market-vote']}/publish")
    snap("admin_film_up", f"/admin/intro/{number['market-vote']}", expect=["The market vote is up.", "Show everyone again"])
    snap("control_film_up", "/admin", expect=["TradeBattle 2.0", "Show it again", "Who has seen it", "watched it."])
    snap("film_card", "/", by=rival, expect=["The market vote", "Got it"])
    must(rival.post(f"/films/{number['market-vote']}/seen", data={"do": "skipped"}).status_code == 204, "a film can be put away")
    must("film-new" not in rival.get("/").text, "a film put away should not come back")
    client.post(f"/admin/intro/{number['main']}/again")
    snap("film_due", "/", by=rival, expect=["TradeBattle 2.0", "with sound"])
    must("data-stage" not in client.get("/").text, "the admin is never shown a film")
    rival.post(f"/films/{number['main']}/seen", data={"do": "completed", "at": "100"})
    must("data-stage" not in rival.get("/").text, "a film seen to the end should not come back")
    client.get("/admin/intro")

    # 10. Signing out, and a sign-in that ran out
    second_device = TestClient(web.app, follow_redirects=False)
    sign_in(second_device, ADMIN_CODE)
    left = second_device.post("/logout")
    must(left.status_code == 303 and left.headers["location"] == "/login" and auth.COOKIE not in second_device.cookies,
         "signing out should drop the cookie")
    must(second_device.get("/").status_code == 303, "a signed-out browser should be sent to sign in")
    must(client.get("/").status_code == 200, "signing out one device should leave the others signed in")
    with new_session() as db:  # a visit after a day away pushes the year out again
        for row in db.scalars(select(SignIn).where(SignIn.player_id == second.id)):
            row.last_seen_at = datetime.now(timezone.utc) - timedelta(days=2)
        db.commit()
    back = rival.get("/")
    must(back.status_code == 200 and "max-age=31536000" in back.headers.get("set-cookie", "").lower(),
         "a returning player's sign-in should be renewed")
    must("set-cookie" not in rival.get("/").headers, "the sign-in should be renewed at most once a day")
    with new_session() as db:
        for row in db.scalars(select(SignIn).where(SignIn.player_id == second.id)):
            row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    expired = rival.get("/")
    must(expired.status_code == 303 and expired.headers["location"] == "/login", "an expired sign-in should end")
    sign_in(rival, RIVAL_CODE)

    # 11. Dev options: a backup, then clearing every week
    must(rival.get("/admin/backup").status_code == 403, "a player should not download the backup")
    dump = client.get("/admin/backup")
    must(dump.status_code == 200 and dump.headers["content-type"].startswith("application/json")
         and "attachment" in dump.headers.get("content-disposition", ""), "the backup should download as a file")
    tables = json.loads(dump.text)["tables"]
    must(len(tables["submissions"]) > 0 and len(tables["trades"]) > 0 and "sign_ins" not in tables
         and all("passcode_hash" not in row for row in tables["players"]), "the backup should hold the weeks, no passcodes")
    client.post("/admin/reset", data={"confirm": "reset"})
    snap("admin_reset_refused", "/admin?open=clear", expect=["Nothing was cleared: type RESET in capitals to confirm."])
    must(rival.post("/admin/reset", data={"confirm": "RESET"}).status_code == 403, "a player should not clear weeks")
    with new_session() as db:
        must(db.scalar(select(func.count()).select_from(Submission)) > 0, "a refused reset should clear nothing")
    client.post("/admin/reset", data={"confirm": "RESET"})
    snap("admin_reset", "/admin?open=clear", expect=["Cleared 10 weeks and", "The season starts again this week, as week 1."])
    snap("home_after_reset", "/", expect=["Week 1", "Waiting for {p1} and {p2}"])
    with new_session() as db:
        must(db.scalar(select(func.count()).select_from(Submission)) == 0
             and db.scalar(select(func.count()).select_from(Trade)) == 0, "the reset should clear uploads and trades")
        must(db.scalar(select(Season)).started_on == services.monday_of(services.today()),
             "after a reset the season should start this week")
        must(db.scalar(select(func.count()).select_from(Player)) == 3, "a reset should keep the players")

    problems = 0
    for state, status, path, html in pages:
        found = audit(html) + [f"missing text: {text!r}" for text in expected.get(state, [])
                               if text not in visible_text(html)]
        if out:
            (out / variant).mkdir(parents=True, exist_ok=True)
            (out / variant / f"{state}.html").write_text(html, encoding="utf-8")
        mark = "ok " if not found else "BAD"
        print(f"  {mark} {variant:7} {state:24} {status} {path}")
        for line in found:
            print(f"        - {line}")
        problems += len(found)
    shutil.rmtree(storage, ignore_errors=True)
    print(f"{variant}: {len(pages)} pages, {problems} problem(s)")
    return 1 if problems else 0


# ---------------------------------------------------------------------------
# The checks
# ---------------------------------------------------------------------------

def _parse(html: str):
    import html5lib

    parser = html5lib.HTMLParser(tree=html5lib.getTreeBuilder("etree"), namespaceHTMLElements=False)
    return parser, parser.parse(html)


def visible_text(html: str) -> str:
    _, doc = _parse(re.sub(r"<template[^>]*>.*?</template>", "", html, flags=re.S))
    parts: list[str] = []

    def walk(node) -> None:
        if node.tag in ("script", "style", "template", "head", "textarea"):  # a textarea holds data, not prose
            parts.append(node.tail or "")
            return
        parts.append(node.text or "")
        for child in node:
            walk(child)
        parts.append(node.tail or "")

    walk(doc.find(".//body"))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def audit(html: str) -> list[str]:
    import html5lib

    found: list[str] = []
    # html5lib predates <template>: check its rows in a table context, then leave it out.
    for inner in re.findall(r"<template[^>]*>(.*?)</template>", html, re.S):
        fragment = html5lib.HTMLParser(namespaceHTMLElements=False)
        fragment.parseFragment(inner, container="tbody")
        found += [f"template markup: {code} {data}" for _, code, data in fragment.errors]
    stripped = re.sub(r"<template[^>]*>.*?</template>", "<template></template>", html, flags=re.S)
    parser, doc = _parse(stripped)
    found += [f"markup: {code} {data} at line {pos[0]}" for pos, code, data in parser.errors]
    elements = [el for el in doc.iter() if isinstance(el.tag, str)]
    parents = {child: parent for parent in elements for child in parent}
    ids = Counter(el.get("id") for el in elements if el.get("id"))
    found += [f"duplicate id {ident!r}" for ident, count in ids.items() if count > 1]
    label_for = {el.get("for") for el in elements if el.tag == "label" and el.get("for")}
    for el in elements:
        if el.tag == "label" and el.get("for") and el.get("for") not in ids:
            found.append(f"label for={el.get('for')!r} points at nothing")
        for attr in ("aria-labelledby", "aria-describedby", "form"):
            for ref in (el.get(attr) or "").split():
                if ref not in ids:
                    found.append(f"<{el.tag} {attr}={ref!r}> points at nothing")
        href = el.get("href") or ""
        if href.startswith("#") and len(href) > 1 and href[1:] not in ids:
            found.append(f"link {href} points at nothing on the page")
        if el.tag == "img" and el.get("alt") is None:
            found.append("image without alt text")
        if el.tag == "button" and not el.get("type"):
            found.append(f"button without a type: {''.join(el.itertext()).strip()!r}")
        if el.tag in ("input", "select", "textarea") and el.get("type") not in ("hidden", "submit"):
            labelled = bool(el.get("aria-label") or el.get("aria-labelledby") or el.get("id") in label_for)
            node = el
            while not labelled and node in parents:
                node = parents[node]
                labelled = node.tag == "label"
            if not labelled:
                found.append(f"<{el.tag} name={el.get('name')!r}> has no label")
    title = doc.find(".//title")
    if title is None or not (title.text or "").strip():
        found.append("no <title>")
    text = visible_text(html)
    for pattern in SUSPICIOUS:
        for match in re.finditer(pattern, text):
            found.append(f"text /{pattern}/: …{text[max(0, match.start() - 40):match.end() + 40]}…")
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, help="also write every page's HTML into this folder")
    parser.add_argument("--force", action="store_true", help="allow a non-local database server")
    parser.add_argument("--variant", choices=("plain", "long"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    os.chdir(ROOT)
    if args.variant:
        sys.exit(run_variant(args.variant, args.out, args.force))
    status, runs = 0, []
    for variant in ("plain", "long"):  # separate processes, side by side: each has its own settings, engine and database
        command = [sys.executable, __file__, "--variant", variant]
        command += ["--out", str(args.out)] if args.out else []
        command += ["--force"] if args.force else []
        runs.append(subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8"))
    for run in runs:  # one report after the other, never mixed
        print(run.communicate()[0], end="")
        status |= run.returncode
    print("OK: every page in every state is clean" if status == 0 else "FAILED: see the problems above")
    sys.exit(status)


if __name__ == "__main__":
    main()
