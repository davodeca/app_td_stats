"""Drive the app in a real browser engine, hidden, against a throw-away local database.

WebKit is Safari's engine, the one every iPhone browser uses, so it stands in for the friend's
iPhone. Playwright runs it headless: no window opens. It never goes near the live site: this
script starts its own server on 127.0.0.1 with its own database (tradebattle_browser, next to
the one in DATABASE_URL, which is never touched) and made-up passcodes.

What it checks: a tap on a tab swaps the page in place (the same document stays, no new page
load), the address, title and lit tab follow, Back and Forward swap too, a form is still an
ordinary page load, and no script error happens on the way. With --shots it keeps a
screenshot of each step for a look at the layout.

Playwright is not one of the app's requirements. Run this with a Python that has it, in its
own environment; the app side (migrations, seed, server) runs with the app's own venv:

    <python with playwright> scripts/check_browser.py [--engine webkit] [--shots DIR]
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
BROWSER_DB = "tradebattle_browser"
# Passcodes for the throw-away database only, made up for these checks.
ADMIN_CODE, RIVAL_CODE = "check-browser-admin-31", "check-browser-rival-32"
KEY_SECRET = "check-browser-only-key-encryption-secret"


# ---------------------------------------------------------------------------
# The server side, run with the app's own Python: python scripts/check_browser.py --serve PORT
# ---------------------------------------------------------------------------

def serve(port: int) -> None:
    from dotenv import dotenv_values
    import psycopg

    url = os.environ.get("DATABASE_URL") or dotenv_values(ROOT / ".env").get("DATABASE_URL") or ""
    parts = urlsplit(url.replace("postgresql+psycopg://", "postgresql://"))
    if parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("DATABASE_URL does not point at a local server; refusing.")
    with psycopg.connect(urlunsplit(parts._replace(path="/postgres")), autocommit=True) as conn:
        conn.execute(f"DROP DATABASE IF EXISTS {BROWSER_DB} WITH (FORCE)")
        conn.execute(f"CREATE DATABASE {BROWSER_DB}")
    storage = Path(tempfile.mkdtemp(prefix="tradebattle-browser-"))
    os.environ.update(DATABASE_URL=urlunsplit(urlsplit(url)._replace(path="/" + BROWSER_DB)),
                      STORAGE_BACKEND="local", STORAGE_LOCAL_DIR=str(storage), APP_TIMEZONE="Europe/Sofia",
                      # Blank, not removed: app.config loads .env, which would put a real key back.
                      GEMINI_API_KEY="", GEMINI_MODEL="", GROQ_API_KEY="", GROQ_MODEL="",
                      ADMIN_PASSCODE=ADMIN_CODE, KEY_ENCRYPTION_SECRET=KEY_SECRET,
                      RESEND_API_KEY="", FEEDBACK_EMAIL_TO="", FEEDBACK_EMAIL_FROM="", RENDER_EXTERNAL_URL="")
    for command in ([sys.executable, "-m", "alembic", "upgrade", "head"],
                    [sys.executable, "-m", "app.seed", "--player1", "David", "--player2", "Rival"]):
        subprocess.run(command, check=True, cwd=ROOT, env=os.environ.copy(), capture_output=True)
    sys.path.insert(0, str(ROOT))
    from app import auth, services
    from app.db import new_session
    from app.models import Player

    with new_session() as db:
        _, second = services.load_context(db).players
        auth.set_passcode(db, db.get(Player, second.id), RIVAL_CODE)
        db.commit()
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=port, log_level="warning")


# ---------------------------------------------------------------------------
# The browser side, run with a Python that has Playwright
# ---------------------------------------------------------------------------

class Checks:
    def __init__(self) -> None:
        self.failed = 0

    def __call__(self, name: str, ok: bool, detail: object = "") -> None:
        print(("  ok  " if ok else "  BAD ") + name + ("" if ok else f"   [{detail}]"))
        self.failed += not ok


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(base: str, server: subprocess.Popen, seconds: float = 120) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise SystemExit(f"the server stopped: {server.stderr.read().decode(errors='replace')[-1500:]}")
        try:
            with urllib.request.urlopen(base + "/healthz", timeout=2):
                return
        except OSError:
            time.sleep(0.3)
    raise SystemExit("the server did not answer within two minutes")


def drive(base: str, engine: str, shots: Path | None) -> int:
    from playwright.sync_api import sync_playwright

    check = Checks()
    errors: list[str] = []
    with sync_playwright() as p:
        browser = getattr(p, engine).launch(headless=True)
        device = p.devices["iPhone 13"] if engine == "webkit" else p.devices["Pixel 7"]
        context = browser.new_context(**device)
        page = context.new_page()
        page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
        # WebKit notes that it ignores the viewport's interactive-widget (Chrome's), as an error. It is not one.
        # Playwright's screenshots add a style of their own, which the page's policy refuses: with
        # --shots those refusals are its, not the app's (a run without --shots has none).
        def noted(msg) -> None:
            if msg.type != "error" or "interactive-widget" in msg.text:
                return
            if shots and msg.text.startswith("Refused to apply a stylesheet"):
                return
            errors.append(f"console: {msg.text}")

        page.on("console", noted)

        def shot(name: str) -> None:
            if shots:
                page.wait_for_timeout(450)  # let the transition finish
                page.screenshot(path=str(shots / f"{engine}-{name}.png"))

        def until(expression: str, seconds: float = 10) -> None:
            """Wait until the expression is true. Polled from here: the page's own policy forbids
            the string evaluation Playwright's wait_for_function uses inside WebKit (as it should)."""
            deadline = time.monotonic() + seconds
            while not page.evaluate(expression):
                if time.monotonic() > deadline:
                    raise SystemExit(f"waited {seconds}s for: {expression} (at {page.url})")
                page.wait_for_timeout(20)

        def same_document() -> bool:
            return page.evaluate("window.__tbMark === 1")

        def tab(href: str) -> float:
            started = time.perf_counter()
            page.locator(f'.subnav a[href="{href}"]').tap()
            # The lit tab, not the address: Breakdown answers with this week's own breakdown address.
            until(f"!!document.querySelector('.subnav [aria-current]')"
                  f" && document.querySelector('.subnav [aria-current]').getAttribute('href') === {href!r}")
            return (time.perf_counter() - started) * 1000

        page.goto(base + "/login")
        page.fill("#passcode", ADMIN_CODE)
        page.locator('form[action="/login"] button[type="submit"]').tap()
        page.wait_for_url(base + "/")
        check("signed in: the scoreboard", "This week" in page.title() or page.locator("main").count() == 1, page.title())
        crashes: list[str] = []
        page.on("crash", lambda: crashes.append(page.url))
        shot("01-home")
        page.evaluate("window.__tbMark = 1")
        page.wait_for_timeout(1200)  # the idle page fetches the other tabs ahead

        took = tab("/history")
        check("History opens in place (same document)", same_document())
        check("the title follows", page.title().startswith("History"), page.title())
        print(f"       History tab: {took:.0f} ms from the tap to the new page")
        shot("02-history")
        took = tab("/breakdown")
        check("Breakdown opens in place, at the week's own address", same_document() and "/breakdown" in page.url, page.url)
        print(f"       Breakdown tab: {took:.0f} ms")
        shot("03-breakdown")
        tab("/submit")
        check("Submit opens in place", same_document() and page.locator('input[type="file"]').count() >= 1)
        shot("04-submit")
        tab("/settings")
        check("Settings opens in place", same_document())
        shot("05-settings")

        page.go_back()
        until("location.pathname === '/submit'")
        check("Back swaps the earlier page in place", same_document() and page.title().startswith("Submit"), page.title())
        page.go_forward()
        until("location.pathname === '/settings'")
        check("Forward too", same_document())

        page.locator('a.list-row[href="/appearance"]').tap()
        until("location.pathname === '/appearance'")
        check("a row in Settings opens in place", same_document())
        page.locator('input[name="theme"][value="light"]').check(force=True)
        check("Appearance still applies at once after a swap",
              page.evaluate("document.documentElement.getAttribute('data-theme')") == "light")
        shot("06-appearance-light")
        page.locator('input[name="theme"][value="dark"]').check(force=True)
        page.locator("a.back-link").tap()
        until("location.pathname === '/settings'")
        check("the way back to Settings opens in place", same_document())

        # The looks: a preset sets several choices at once; LARP and glass must not push anything
        # past the screen's edge, and the glass bars must really be frosted in this engine.
        page.locator('a.list-row[href="/appearance"]').tap()
        until("location.pathname === '/appearance'")
        page.locator('button[data-preset][value="terminal"]').tap()
        look = page.evaluate("['theme','style','glass','density'].map(k => document.documentElement.getAttribute('data-' + k))")
        check("the Terminal look sets theme, style, bars and spacing at once", look == ["black", "larp", "solid", "compact"], look)
        check("and is shown as the chosen look",
              page.locator('button[data-preset][value="terminal"]').get_attribute("aria-pressed") == "true")
        page.locator('input[name="glass"][value="glass"]').check(force=True)
        page.locator('input[name="start"][value="submit"]').check(force=True)
        page.locator('input[name="icon"][value="mono"]').check(force=True)
        touch = page.evaluate("document.querySelector('link[rel=\"apple-touch-icon\"]').getAttribute('href')")
        check("the Home Screen icon an iPhone would take follows the pick", touch == "/static/icons/icon-180-mono.png", touch)
        page.locator('input[name="icon"]').first.scroll_into_view_if_needed()
        shot("07-appearance-icons")
        check("choosing another bar style un-marks the look",
              page.locator('button[data-preset][value="terminal"]').get_attribute("aria-pressed") == "false")
        shot("07-appearance-larp-glass")
        page.goto(base + "/start")
        check("the app opens on the tab chosen under Opens on", page.url == base + "/submit", page.url)
        page.evaluate("window.__tbMark = 1")
        frosted = page.evaluate("(() => { const s = getComputedStyle(document.querySelector('.subnav'));"
                                " return (s.webkitBackdropFilter || s.backdropFilter || '') })()")
        check("glass: the tab bar is frosted", "blur" in frosted, frosted)
        for href in ("/", "/history", "/breakdown", "/settings"):
            tab(href)
            wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            check(f"LARP + glass + compact: {href} fits the screen", wide <= 0, f"{wide}px too wide")
            shot("08-larp" + href.replace("/", "-").rstrip("-"))
        check("all of that in place too", same_document())

        tab("/")
        page.evaluate("window.scrollTo(0, 400)")
        page.locator('.subnav a[href="/"]').tap()
        until("window.scrollY === 0", 3)
        check("the tab you are on scrolls back to the top", same_document())

        # Alerts: the page works out where this browser stands (WebKit here: no push in a tab on an
        # iPhone, so it points to the Home Screen app), and the choices save for the player.
        tab("/settings")
        page.locator('a.list-row[href="/alerts"]').tap()
        until("location.pathname === '/alerts' && document.querySelector('[data-push-mode]') !== null", 10)
        mode = page.evaluate("document.querySelector('[data-push]').getAttribute('data-push-mode')")
        check("alerts: the page says where this browser stands", mode in ("off", "on", "ios", "unsupported", "blocked"),
              mode)
        said = page.evaluate("document.querySelector('[data-push-state]').textContent")
        check("alerts: in words", said and said != "Checking this device.", said)
        wide = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        check("alerts: fits the screen", wide <= 0, f"{wide}px too wide")
        shot("09-alerts")
        page.locator('input[name="on"][value="submitted"]').tap()
        page.locator('form[action="/alerts"] button[type="submit"]').tap()
        page.wait_for_url(lambda url: "note=saved" in url)
        kept = page.evaluate("[...document.querySelectorAll('input[name=on]')].map(i => i.value + ':' + i.checked).join()")
        check("alerts: a choice is saved for the player", kept == "closing:true,overtaken:true,submitted:false,results:true",
              kept)
        shot("09-alerts-saved")
        page.evaluate("window.__tbMark = 1")

        tab("/settings")
        page.locator('form[action="/logout"] button').tap()
        page.wait_for_url(lambda url: "/login" in url)
        check("a form is an ordinary page load (sign out)", not same_document())
        check("no script errors on the way", not errors, errors[:5])
        check("the page never crashed", not crashes, crashes)
        browser.close()
    return check.failed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--serve", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--engine", default="webkit", choices=("webkit", "chromium"))
    parser.add_argument("--shots", type=Path, help="keep a screenshot of each step here")
    parser.add_argument("--app-python", default=str(ROOT / "venv" / "Scripts" / "python.exe"),
                        help="the app's own Python (default: venv\\Scripts\\python.exe)")
    args = parser.parse_args()
    if args.serve:
        serve(args.serve)
        return
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    server = subprocess.Popen([args.app_python, str(Path(__file__).resolve()), "--serve", str(port)],
                              cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        wait_for(base, server)
        failed = drive(base, args.engine, args.shots)
    finally:
        server.terminate()
        server.wait(timeout=20)
    print("OK: every check passed" if not failed else f"FAILED: {failed} check(s)")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
