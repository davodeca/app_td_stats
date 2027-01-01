"""Web layer: routes only. Logic lives in services.py and the pure modules."""
from __future__ import annotations

import contextlib
import hashlib
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Optional, Sequence
from urllib.parse import urlencode

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select, text
from sqlalchemy.exc import DataError, DBAPIError
from sqlalchemy.orm import Session, object_session as sa_object_session
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import (activity, admin, auth, awake, changes, control, edits, doctor, extraction, feedback, icons, insight, jobs, keys, memory, present, push,
               services, shared, voting, widget)
from .config import BASE_DIR, ConfigError, get_settings
from .db import get_db, new_session
from .gemini import GeminiClient
from .groq import GroqClient
from .models import Capture, Feedback, Player, StoredPicture, Submission, Week, utcnow
from .storage import Storage, StorageError, get_storage
from .desk import Desk
from .terminal import TERMS

STATIC_DIR = BASE_DIR / "static"


# ---------------------------------------------------------------------------
# Sign-in: every page needs it, except these (and /static/*, which is a mount)
# ---------------------------------------------------------------------------

OPEN_PATHS = {"/login", "/install", "/healthz", "/manifest.json", "/sw.js",
              "/favicon.ico", "/apple-touch-icon.png",
              "/widget.json",  # opened by a widget key instead of the cookie (app/widget.py)
              "/.well-known/assetlinks.json"}




class SignInRequired(Exception):
    """Raised by the guard; answered with a trip to the sign-in page."""


class AppClosed(Exception):
    """Raised by the guard for everyone but the admin while the app is closed. Its text is the admin's note."""


def _database_answers() -> bool:
    try:
        with new_session() as db:
            db.execute(text("SELECT 1"))
        return True
    except (DBAPIError, ConfigError):
        return False


def feature_of(request: Request) -> str:
    """The part of the app (control.FEATURES) a request belongs to, for the ones the admin can turn off."""
    path = request.url.path
    if path == "/pictures":  # the library; a picture opened from a day or an order stays
        return "pictures"
    if request.method == "POST" and path.startswith("/week/") and path.endswith(("/review", "/insight")):
        return "reviews"
    first = path.split("/")[1]
    return {"challenges": "challenge", "desk": "desk", "feedback": "feedback"}.get(first, "")


def has_part(viewer: Optional[auth.Viewer], shell: Optional[dict], feature: str) -> bool:
    """Whether to show this person a part of the app. The admin always has all of it."""
    return bool(viewer is not None and viewer.is_admin) or not shell or shell["ctx"].rules.has(feature, viewer.id if viewer else None)


def current_viewer(request: Request) -> Optional[auth.Viewer]:
    """Who is signed in, for every route. Nobody: off to /login.

    The database is only opened when the browser holds a sign-in cookie. The one
    exception to signing in is the Status page while the database is down: it is
    the page that says so, and nobody could sign in to see it.
    """
    path = request.url.path
    if path in OPEN_PATHS:
        return None
    token = request.cookies.get(auth.COOKIE, "")
    if not token:
        if path == "/status" and not _database_answers():
            return None
        raise SignInRequired()
    rules = None
    try:
        with new_session() as db:
            viewer, refreshed = auth.viewer_for(db, token, services.monday_of(services.today()))
            if viewer is not None:
                rules = control.rules(db)
                if viewer.is_admin and rules.admin["mode"] == "player":
                    viewer = replace(viewer, is_admin=False)  # the admin uses the app the way a player has it
                    request.state.as_player = True
    except (DBAPIError, ConfigError):
        if path == "/status":
            return None
        raise
    if viewer is None:
        raise SignInRequired()
    request.state.viewer = viewer
    request.state.refresh_sign_in = refreshed
    if not viewer.is_admin and path not in ("/logout", "/admin/mode"):
        if rules.app["closed"]:
            raise AppClosed(rules.app["closed_note"])
        if (part := feature_of(request)) and not rules.has(part, viewer.id):
            raise HTTPException(403, "The admin has turned this part of the app off for now.")
    return viewer


def as_player(request: Request) -> bool:
    """Whether this is the admin in Player mode (control.MODES): no admin pages, but the way back to them."""
    return getattr(request.state, "as_player", False)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    awake.start()  # on Render only: visits itself so the free plan does not put it to sleep
    push.start()  # on Render only: the clock for "week closing soon" and "week results"
    yield


app = FastAPI(title="TradeBattle", docs_url=None, redoc_url=None, openapi_url=None,
              dependencies=[Depends(current_viewer)], lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
templates.env.globals["fmt"] = present
templates.env.globals["zone"] = services.app_tz  # the battle's timezone, for times the app records
templates.env.globals["clip_time"] = lambda frame_index: services.clip_time(frame_index / get_settings().video_fps)
templates.env.globals["breakdown_open"] = services.breakdown_open  # Friday's market close has passed
templates.env.globals["has_part"] = has_part
templates.env.globals["as_player"] = as_player
templates.env.globals["admin_modes"] = control.MODES
templates.env.globals["admin_tabs"] = (
    ("players", "/admin/players", "Players"), ("weeks", "/admin/weeks", "Weeks"), ("market", "/admin/market", "Vote"),
    ("intro", "/admin/intro", "Films"), ("record", "/admin/record", "Record"),
)
templates.env.globals["quota_reset"] = services.quota_reset  # "10:00 EET (midnight Pacific time)"


def _asset_version() -> str:
    digest = hashlib.sha256()
    # The icons too: the service worker caches them under this version, so a new icon
    # must make a new version or phones keep the old one.
    for name in ("app.css", "app.js", "desk.js", "film.css", "film.js", "sw.js",
                 *sorted(f"{folder}/{p.name}" for folder in ("icons", "films") for p in (STATIC_DIR / folder).iterdir())):
        digest.update((STATIC_DIR / name).read_bytes())
    return digest.hexdigest()[:12]


ASSET_VERSION = _asset_version()
templates.env.globals["asset_version"] = ASSET_VERSION

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "font-src 'self'; img-src 'self' data:; media-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
)
# Chrome applies form-action to where a form's answer redirects too. The Widget page's
# "Connect the widget on this phone" redirects to the app's intent link, so that page alone
# also allows intent: (app/widget.py, connect_link).
CONTENT_SECURITY_POLICY_TO_APP = CONTENT_SECURITY_POLICY.replace("form-action 'self'", "form-action 'self' intent:")


@app.middleware("http")
async def response_headers(request: Request, call_next):
    response = await call_next(request)
    if getattr(request.state, "refresh_sign_in", False):  # a visit keeps the device signed in for another year
        set_sign_in_cookie(request, response, request.cookies.get(auth.COOKIE, ""))
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if response.headers.get("content-type", "").startswith("text/html"):
        # Pages hold live scores. A stale result is worse than a slow load.
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            CONTENT_SECURITY_POLICY_TO_APP if getattr(request.state, "form_to_app", False) else CONTENT_SECURITY_POLICY)
    return response


def set_sign_in_cookie(request: Request, response: Response, token: str) -> None:
    response.set_cookie(
        auth.COOKIE, token, max_age=int(auth.LIFETIME.total_seconds()), path="/",
        httponly=True, samesite="lax", secure=request.url.scheme == "https",
    )


def viewer_of(request: Request) -> Optional[auth.Viewer]:
    return getattr(request.state, "viewer", None)


def sign_in_key(request: Request) -> str:
    """This device's sign-in, as a key for things kept in memory for it (never the token itself)."""
    return auth.token_hash(request.cookies.get(auth.COOKIE, ""))


def get_gemini() -> Optional[GeminiClient]:
    settings = get_settings()
    return GeminiClient(settings.gemini_api_key, settings.gemini_model)


def get_groq() -> Optional[GroqClient]:
    """The second reader; None when it is not set up (Gemini then reads both passes)."""
    settings = get_settings()
    client = GroqClient(settings.groq_api_key, settings.groq_model)
    return client if client.ready else None


def shared_providers() -> list[str]:
    """The server's readers that are set up, for the budget shown on pages."""
    settings = get_settings()
    groq = ["groq"] if settings.groq_api_key and settings.groq_model else []
    return ["gemini"] + groq


def storage_dependency() -> Storage:
    return get_storage()


def storage_problem() -> str:
    """Why captures cannot be stored right now, or an empty string. Contacts nothing."""
    try:
        get_storage()
    except ConfigError as exc:
        return str(exc)
    return ""


# ---------------------------------------------------------------------------
# Shared page context (the top bar appears on every page)
# ---------------------------------------------------------------------------

def shell(db: Session) -> Optional[dict]:
    ctx = services.load_context(db)
    if ctx is None:
        return None
    _starting_look.update(look=ctx.rules.look, for_all=ctx.rules.app["look_all"])
    book, now, zone = voting.load(db, ctx.season), services.now(), services.app_tz()
    voting.settle(db, ctx, book, now, zone)  # a vote that has closed is decided on the first page after it
    data = services.load_season(db, ctx, book)
    close = services.week_close(ctx.current)
    playing = ctx.roster(ctx.current)
    return {
        "db": db,  # the desk (LARP) reads what its panes ask for while the page is drawn (app/desk_pages.py)
        "ctx": ctx,
        "data": data,
        "playing": playing,  # who this week is between
        "record": [(p, data.summary.players[p.id].weeks_won) for p in playing],
        "confirmed_now": {p.id: (p.id, ctx.current.id) in data.confirmed for p in playing},
        "close_iso": close.isoformat(),
        "countdown": present.countdown(close, datetime.now(close.tzinfo)),
        "current_number": ctx.number(ctx.current),
        "market": book.official(ctx.current.week_start),  # the one that counts this week; None: every market
        "vote": voting.current(db, ctx, book, now, zone),
        "tied": (row := book.weeks.get(ctx.current.week_start)) is not None and row.how == "tied",
    }


def render(request: Request, name: str, context: dict, status_code: int = 200) -> HTMLResponse:
    context.setdefault("me", viewer_of(request))
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def require_admin(request: Request) -> auth.Viewer:
    viewer = viewer_of(request)
    if viewer is None or not viewer.is_admin:
        raise HTTPException(403, "Only the admin can open this page.")
    return viewer


def require_owner(request: Request, player_id: int) -> None:
    """Uploads and confirmations belong to the player (or the admin, who can fix anyone's)."""
    viewer = viewer_of(request)
    if viewer is None or not viewer.may_act_for(player_id):
        raise HTTPException(403, "This upload belongs to another player.")


def not_seeded(request: Request) -> HTMLResponse:
    return render(request, "setup.html", {"shell": None, "title": "Setup"})


def standings(base: dict) -> list[dict]:
    data = base["data"]
    players = {p.id: p for p in base["ctx"].season_players()}  # not someone added and removed before playing
    ranked = [pid for pid in data.summary.ranking if pid in players]
    return [
        {"rank": rank, "player": players[pid], "season": data.summary.players[pid]}
        for rank, pid in enumerate(ranked, 1)
    ]


PUT_AWAY = "That is from a week the admin put away. It is kept, but not shown."


def must_show(db: Session, week: Week) -> None:
    """Nothing from a week the admin put away opens, whatever its address."""
    if not control.rules(db).shown(week.week_start):
        raise HTTPException(404, PUT_AWAY)


def find_week(base: dict, week_start: str) -> Week:
    try:
        wanted = date.fromisoformat(week_start)
    except ValueError as exc:
        raise HTTPException(404, "That week does not exist.") from exc
    for week in base["ctx"].weeks:
        if week.week_start == wanted:
            return week
    raise HTTPException(404, "That week is not part of this season.")


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------

@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


# ---------------------------------------------------------------------------
# Signing in and out
# ---------------------------------------------------------------------------

def login_page(request: Request, *, next_path: str = "/", error: str = "", status_code: int = 200,
               nobody: bool = False) -> HTMLResponse:
    return render(request, "login.html", {
        "shell": None, "next": auth.safe_next(next_path), "error": error, "nobody": nobody, "title": "Sign in",
    }, status_code=status_code)


def client_key(request: Request) -> str:
    return auth.client_address(request)


@app.get("/login", response_class=HTMLResponse)
def login_get(request: Request, next: str = "/"):
    token = request.cookies.get(auth.COOKIE, "")
    nobody = False
    try:
        with new_session() as db:
            if token and auth.viewer_for(db, token, services.monday_of(services.today()))[0] is not None:
                return RedirectResponse(auth.safe_next(next), status_code=303)  # already signed in
            nobody = not auth.anyone_can_sign_in(db)
    except (DBAPIError, ConfigError):
        pass  # the form still shows; signing in will say what is wrong
    return login_page(request, next_path=next, nobody=nobody)


@app.post("/login")
def login_post(request: Request, passcode: str = Form(""), next: str = Form("/")):
    key = client_key(request)
    wait = auth.throttle.blocked_for(key)
    if wait:
        minutes = max(1, -(-wait // 60))
        activity.record("sign-in-refused", request, reason="too many wrong passcodes")
        return login_page(request, next_path=next, status_code=429,
                          error=f"Too many wrong passcodes. Try again in {present.plural(minutes, 'minute')}.")
    if not auth.normalise(passcode):
        return login_page(request, next_path=next, error="Type your passcode.", status_code=400)
    with new_session() as db:
        player = auth.find_player(db, passcode, services.monday_of(services.today()))
        if player is None:
            auth.throttle.failed(key)
            activity.record("sign-in-refused", request, reason="wrong passcode")
            return login_page(request, next_path=next, status_code=400,
                              error="That passcode does not match anyone. Check it with whoever runs the battle.")
        auth.throttle.succeeded(key)
        token = auth.sign_in(db, player, device=request.headers.get("user-agent", ""))
        activity.record("sign-in", request, player=player.id, name=player.name)
    response = RedirectResponse(auth.safe_next(next), status_code=303)
    set_sign_in_cookie(request, response, token)
    return response


@app.post("/logout")
def logout(request: Request):
    token = request.cookies.get(auth.COOKIE, "")
    if token:
        with new_session() as db:
            auth.sign_out(db, token)
        viewer = viewer_of(request)
        activity.record("sign-out", request, player=viewer.id if viewer else None,
                        name=viewer.name if viewer else None)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(auth.COOKIE, path="/")
    return response


@app.get("/logout")
def logout_get():
    return RedirectResponse("/", status_code=303)


@app.get("/start")
def start(request: Request):
    """Where the installed app opens (the manifest's start_url and the Android app's address):
    the tab chosen under Appearance, This week unless another was picked."""
    return RedirectResponse(START_PATHS[appearance_of(request)["start"]], status_code=303)


@app.get("/", response_class=HTMLResponse)
def home(request: Request, tasks: BackgroundTasks, db: Session = Depends(get_db)):
    base = shell(db)
    if base is None:
        return not_seeded(request)
    detail = services.week_detail(db, base["data"], base["ctx"].current)
    return render(request, "index.html", {
        "shell": base, "detail": detail, "standings": standings(base), "late": late_week(base),
        "week_days": days_by_player(db, base, detail.week),
        "challenge": challenge_pages.summary(db, viewer_of(request), tasks),
        "title": f"Week {detail.number}",
    })


def days_by_player(db: Session, base: dict, week: Week) -> dict:
    """Each player's days of a week, for the strip under their block on the scoreboard."""
    ctx = base["ctx"]
    still_open = week in services.submittable_weeks(ctx)
    return {
        person.id: services.player_days(db, person, week, db.scalar(select(Submission).where(
            Submission.player_id == person.id, Submission.week_id == week.id)), open_for_late=still_open)
        for person in ctx.roster(week)
    }


def late_week(base: dict) -> Optional[dict]:
    """Last week, if someone has still not confirmed it and it still takes days (control.Rules.late)."""
    ctx, data = base["ctx"], base["data"]
    if len(ctx.weeks) < 2 or ctx.weeks[-2] not in services.submittable_weeks(ctx):
        return None
    week = ctx.weeks[-2]
    missing = [p for p in ctx.roster(week) if (p.id, week.id) not in data.confirmed]
    if not missing:
        return None
    entries = [(p, data.drafts.get((p.id, week.id))) for p in missing]  # (player, unconfirmed upload or None)
    return {"week": week, "number": ctx.number(week), "missing": missing, "entries": entries}


@app.get("/week/{week_start}", response_class=HTMLResponse)
def week_page(request: Request, week_start: str, saved: str = "", day: str = "", db: Session = Depends(get_db)):
    base = shell(db)
    if base is None:
        return not_seeded(request)
    week = find_week(base, week_start)
    detail = services.week_detail(db, base["data"], week)
    review = services.latest_review(db, week)
    confirmed_times = [pw.submission.confirmed_at for pw in detail.players if pw.submission]
    key = ("review", week.id)
    writing = jobs.writing_since(key)
    return render(request, "week.html", {
        "shell": base, "detail": detail, "review": review, "writing": writing,
        "week_days": days_by_player(db, base, week),
        "review_error": "" if writing is not None else jobs.last_problem(key, review.created_at if review else None),
        # Just confirmed: say so once (app.js drops the query if the page reloads itself later).
        "saved": next((pw for pw in detail.players if str(pw.player.id) == saved and pw.saved), None),
        "saved_day": picked_day(day),
        "review_stale": bool(review and confirmed_times and review.created_at < max(confirmed_times)),
        "title": f"Week {detail.number}",
    })


@app.post("/week/{week_start}/review")
def review_generate(
    week_start: str, db: Session = Depends(get_db), gemini: Optional[GeminiClient] = Depends(get_gemini),
):
    """Check what can be checked at once, then write the review in the background."""
    base = shell(db)
    if base is None:
        raise HTTPException(404, "Not set up yet.")
    week = find_week(base, week_start)
    detail = services.week_detail(db, base["data"], week)
    key = ("review", week.id)
    problem = services.review_blocked(db, gemini, detail)
    if problem:
        jobs.note_problem(key, problem)
    else:
        week_id = week.id

        def work() -> str:
            with new_session() as session:
                ctx = services.load_context(session)
                target = next(w for w in ctx.weeks if w.id == week_id)
                fresh = services.week_detail(session, services.load_season(session, ctx), target)
                return services.generate_week_review(session, gemini, fresh)[1]

        jobs.start_writing(key, work)
    return RedirectResponse(f"/week/{week.week_start}#review", status_code=303)


def breakdown_path(week: Week, scope: str) -> str:
    return f"/week/{week.week_start}/breakdown" + ("/season" if scope == "season" else "")


@app.get("/breakdown")
def breakdown_current(db: Session = Depends(get_db)):
    base = shell(db)
    if base is None:
        return RedirectResponse("/", status_code=303)
    return RedirectResponse(breakdown_path(services.latest_open_week(base["ctx"]), "week"), status_code=303)


# The parts of a report a person can unfold, the same on every player's panel. What is open is kept
# on the device (cookie, written by static/app.js), so the page arrives the way it was left.
REPORT_PARTS = ("compare", "notes", "figures", "keywords", "stops", "size", "split", "read", "grades")


def report_parts(request: Request) -> list[str]:
    asked = request.cookies.get("tb-report", "").split(".")
    return [name for name in REPORT_PARTS if name in asked]


def _breakdown(request: Request, week_start: str, scope: str, db: Session):
    base = shell(db)
    if base is None:
        return not_seeded(request)
    week = find_week(base, week_start)
    view = services.week_breakdown(db, base["data"], week, scope)
    paths = {"week": breakdown_path(week, "week"), "season": breakdown_path(week, "season")}
    title = f"Breakdown, week {view.detail.number}" + (" (season)" if scope == "season" else "")
    if not services.breakdown_open(week, base["ctx"]):
        # Before Friday's close the page says when it opens and nothing else: a weekly read, not a running one.
        opens = services.breakdown_opens(week)
        ctx = base["ctx"]
        earlier = [w for w in ctx.weeks if w.week_start < week.week_start and services.breakdown_open(w, ctx)]
        previous = earlier[-1] if earlier else None
        return render(request, "breakdown.html", {
            "shell": base, "view": view, "detail": view.detail, "paths": paths, "title": title,
            "locked": True, "opens": opens, "countdown": present.countdown(opens, services.now()),
            "previous": {"path": breakdown_path(previous, scope),
                         "number": ctx.number(previous)} if previous else None,
        })
    stored = services.latest_insight(db, week, scope)
    stale = bool(stored and stored.input_hash != insight.payload_hash(services.insight_payload(view)))
    if stale and scope == "season" and base["ctx"].earlier:
        stored, stale = None, False  # it was written about weeks that no page shows any more
    if not stale:
        services.attach_grades(view, stored)  # trip numbers may have moved if the trades changed
    key = (week.id, scope)
    writing = jobs.writing_since(key)
    return render(request, "breakdown.html", {
        "shell": base, "view": view, "detail": view.detail, "insight": stored, "insight_stale": stale,
        "writing": writing,
        "insight_error": "" if writing is not None else jobs.last_problem(key, stored.created_at if stored else None),
        "paths": paths, "title": title, "locked": False, "parts": report_parts(request), "all_parts": REPORT_PARTS,
    })


@app.get("/week/{week_start}/breakdown", response_class=HTMLResponse)
def breakdown_week(request: Request, week_start: str, db: Session = Depends(get_db)):
    return _breakdown(request, week_start, "week", db)


@app.get("/week/{week_start}/breakdown/season", response_class=HTMLResponse)
def breakdown_season(request: Request, week_start: str, db: Session = Depends(get_db)):
    return _breakdown(request, week_start, "season", db)


def _insight_generate(week_start: str, scope: str, db: Session, gemini: Optional[GeminiClient]):
    """Check what can be checked at once, then write the breakdown in the background:
    a busy model has taken minutes to answer, longer than a phone waits for a page."""
    base = shell(db)
    if base is None:
        raise HTTPException(404, "Not set up yet.")
    week = find_week(base, week_start)
    if not services.breakdown_open(week, base["ctx"]):
        return RedirectResponse(breakdown_path(week, scope), status_code=303)  # the page says when it opens
    view = services.week_breakdown(db, base["data"], week, scope)
    key = (week.id, scope)
    problem = services.insight_blocked(db, gemini, view)
    if problem:
        jobs.note_problem(key, problem)
    else:
        week_id = week.id

        def work() -> str:
            with new_session() as session:
                ctx = services.load_context(session)
                target = next(w for w in ctx.weeks if w.id == week_id)
                fresh = services.week_breakdown(session, services.load_season(session, ctx), target, scope)
                return services.generate_insight(session, gemini, fresh)[1]

        jobs.start_writing(key, work)
    return RedirectResponse(f"{breakdown_path(week, scope)}#insight", status_code=303)


@app.post("/week/{week_start}/breakdown/insight")
def insight_week(week_start: str, db: Session = Depends(get_db), gemini: Optional[GeminiClient] = Depends(get_gemini)):
    return _insight_generate(week_start, "week", db, gemini)


@app.post("/week/{week_start}/breakdown/season/insight")
def insight_season(
    week_start: str, db: Session = Depends(get_db), gemini: Optional[GeminiClient] = Depends(get_gemini),
):
    return _insight_generate(week_start, "season", db, gemini)


@app.get("/history", response_class=HTMLResponse)
def history(request: Request, db: Session = Depends(get_db)):
    base = shell(db)
    if base is None:
        return not_seeded(request)
    data, ctx = base["data"], base["ctx"]
    open_ids = {w.id for w in services.submittable_weeks(ctx)}
    columns = ctx.season_players()
    now = utcnow()
    rows = []
    for index in range(len(ctx.weeks) - 1, -1, -1):
        week = ctx.weeks[index]
        winner_id = data.summary.winners[index]
        gaps = [
            data.confirmed[(p.id, week.id)] for p in ctx.players
            if (p.id, week.id) in data.confirmed and not data.confirmed[(p.id, week.id)].reconciled
        ]
        rows.append({
            "week": week,
            "number": ctx.number(week),
            "decided": data.summary.decided[index],
            "winner": next((p for p in ctx.players if p.id == winner_id), None),
            "returns": [(p, data.summary.players[p.id].chain[index].return_pct) for p in columns],
            "gaps": gaps,
            "market": data.book.official(week.week_start),
            "void": ctx.rules.void(week.week_start),
            "named": ctx.rules.winner(week.week_start) is not None,  # by the admin's word, whoever it is
            "open": week.id in open_ids,  # still takes submissions (this week, or last week late)
            "running": now < services.week_close(week),  # a lead, not yet a win
        })
    return render(request, "history.html", {"shell": base, "rows": rows, "columns": columns, "title": "History"})


# ---------------------------------------------------------------------------
# Submit and confirm
# ---------------------------------------------------------------------------

def upload_target(request: Request, ctx: services.Context, wanted: str = "") -> Optional[Player]:
    """Whose days an upload goes to. Nobody picks: it is always the person signed in. Only the admin can
    name someone else, from that player's row on the Admin page. None: not theirs to send, or no open week."""
    viewer = viewer_of(request)
    if viewer is None:
        return None
    wanted = wanted or str(viewer.id)
    person = next((p for p in ctx.players if str(p.id) == wanted), None)
    if person is None or not viewer.may_act_for(person.id):
        return None
    if viewer.is_admin and person.id != viewer.id:
        return person if any(ctx.plays(person.id, w) for w in ctx.weeks) else None
    return person if any(ctx.plays(person.id, w) for w in services.submittable_weeks(ctx)) else None


def upload_stop(request: Request, ctx: services.Context, player_id: int) -> str:
    """Why this player cannot send, confirm or change anything now (control.Rules). The admin always can."""
    viewer = viewer_of(request)
    return "" if viewer is not None and viewer.is_admin else ctx.rules.upload_stop(player_id)


def may_send(request: Request, ctx: services.Context, player_id: int) -> None:
    if reason := upload_stop(request, ctx, player_id):
        raise HTTPException(403, reason)


def reading_budget(request: Request, db: Session) -> dict:
    """Today's shared readings for the Submit page, and whether this player has an own key."""
    budget = services.shared_budget(db, get_settings(), shared_providers())
    viewer = viewer_of(request)
    return {
        "calls_left": sum(left for _, left, _ in budget), "calls_cap": sum(cap for _, _, cap in budget),
        "own_keys": sorted(keys.saved(db, viewer.id)) if viewer else [],
    }


def default_day(today: date, weeks: list[dict]) -> Optional[date]:
    """The day the Submit page starts on: today on a weekday, the Friday before on a weekend."""
    choosable = [d.day for wk in weeks for d in wk["days"] if d.day <= today]
    if not choosable:
        return None
    wanted = today if today.weekday() < 5 else today - timedelta(days=today.weekday() - 4)
    return wanted if wanted in choosable else max(choosable)


def day_weeks(db: Session, base: dict, player: Optional[Player]) -> list[dict]:
    """The weeks a player can send days for, newest first, each with its seven days."""
    if player is None:
        return []
    ctx = base["ctx"]
    return [
        {"week": week, "number": ctx.number(week), "late": week.id != ctx.current.id,
         "days": services.player_days(db, player, week, db.scalar(select(Submission).where(
             Submission.player_id == player.id, Submission.week_id == week.id)), open_for_late=True)}
        for week in services.submittable_weeks(ctx, player)
    ]


def submit_form(request: Request, base: dict, db: Session, *, errors=(), values=None, status_code=200):
    ctx = base["ctx"]
    values = dict(values or {})
    # Someone else's id in the address or the form is ignored here; the upload itself refuses it.
    chosen_player = upload_target(request, ctx, values.get("player_id", "")) or upload_target(request, ctx)
    players = [chosen_player] if chosen_player else []
    weeks = [w for w in services.submittable_weeks(ctx) if any(ctx.plays(p.id, w) for p in players)]
    waiting = base["data"].drafts
    drafts = [
        (player, week, waiting[(player.id, week.id)]) for week in weeks for player in players
        if (player.id, week.id) in waiting
    ]
    # What each week already holds, so a new upload can add a day to it.
    so_far = [
        {"player": player, "week": week, "submission": sub, "trades": len(sub.trades),
         "days": len((sub.checks or {}).get("days", [])) or 1}
        for week in weeks for player in players
        if (sub := base["data"].saved(player.id, week.id)) is not None
    ]
    weeks_of_days = day_weeks(db, base, chosen_player)
    today = services.today()
    picked = None
    with contextlib.suppress(ValueError):
        picked = date.fromisoformat(values.get("day", ""))
    if picked is None or not any(d.day == picked and d.day <= today for wk in weeks_of_days for d in wk["days"]):
        picked = default_day(today, weeks_of_days)
    settings = services.upload_settings(get_settings(), ctx.rules)
    reused = again_from(db, chosen_player, [int(u) for u in values.get("use") or [] if str(u).isdigit()]) if chosen_player else []
    return render(request, "submit.html", {
        "stopped": upload_stop(request, ctx, chosen_player.id) if chosen_player else "",
        "reused": memory.items(db, reused), "day_offered": not values.get("day"),
        "aside": memory.search(db, chosen_player.id, memory.Search(state="aside"), private=True, first=ctx.rules.first).total if chosen_player else 0,
        "chosen_player": chosen_player, "day_weeks": weeks_of_days, "picked_day": picked, "today": today,
        "shared": shared.held(sign_in_key(request)),
        "shell": base, "players": players, "weeks": weeks, "errors": list(errors), "values": values,
        "week_numbers": {w.id: ctx.number(w) for w in weeks},
        "drafts": drafts, "so_far": so_far,
        **reading_budget(request, db),
        "max_images": settings.max_images_per_submission,
        "max_seconds": settings.max_video_frames // settings.video_fps, "recordings": ctx.rules.app["recordings"],
        "max_upload_mb": settings.max_upload_mb,
        "key_missing": not (settings.gemini_api_key and settings.gemini_model),
        "storage_problem": storage_problem(),
        "title": "Submit",
    }, status_code=status_code)


@app.get("/submit", response_class=HTMLResponse)
def submit_page(request: Request, player: str = "", week: str = "", day: str = "", use: list[int] = Query(default=[]),
                db: Session = Depends(get_db)):
    base = shell(db)
    if base is None:
        return not_seeded(request)
    if week and not day:  # an older link that names the week: start on its last day that can be sent
        with contextlib.suppress(ValueError):
            start = date.fromisoformat(week)
            day = min(start + timedelta(days=4), services.today()).isoformat()
    return submit_form(request, base, db, values={"player_id": player, "week_start": week, "day": day, "use": [str(u) for u in use]})


@app.post("/submit")
def submit_upload(
    request: Request,
    player_id: str = Form(""),
    week_start: str = Form(""),
    day: str = Form(""),
    end_equity: str = Form(""),
    notes: str = Form(""),
    mode: str = Form("add"),
    use_shared: str = Form(""),
    picture: list[int] = Form(default=[]),
    day_as_offered: str = Form(""),
    save_when_clean: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    db: Session = Depends(get_db),
    gemini: Optional[GeminiClient] = Depends(get_gemini),
    groq: Optional[GroqClient] = Depends(get_groq),
):
    base = shell(db)
    if base is None:
        return not_seeded(request)
    ctx = base["ctx"]
    try:
        storage = get_storage()
    except ConfigError as exc:
        return submit_form(request, base, db, errors=[
            f"Picture storage is not set up on the server ({exc}). Nothing was saved. See the Status page.",
        ], status_code=503)
    mode = "replace" if mode == "replace" else "add"
    values = {"player_id": player_id, "week_start": week_start, "day": day, "end_equity": end_equity,
              "notes": notes, "mode": mode, "use": [str(p) for p in picture], "save_when_clean": save_when_clean}
    errors = []
    player = upload_target(request, ctx, player_id)
    if player is None:
        errors.append("That player has no open week to send pictures for." if viewer_of(request).is_admin
                      else "You can only upload your own pictures.")
    elif reason := upload_stop(request, ctx, player.id):
        errors.append(reason)
    trading_day = picked_day(day)
    if trading_day is not None:
        week = services.week_of_day(ctx, trading_day)
        if week is not None and week_start and week.week_start.isoformat() != week_start:
            week = None
        if trading_day > services.today():
            week = None
            errors.append("That day has not come yet. Choose today or an earlier day.")
    else:
        week = next((w for w in services.submittable_weeks(ctx, player) if w.week_start.isoformat() == week_start), None)
    if week is not None and player is not None and week not in services.submittable_weeks(ctx, player):
        week = None
        errors.append("That day's week is closed, so it takes no more pictures.")
    elif week is None and not errors:
        errors.append("Choose the day you are sending pictures for.")
    # An older Submit form sent the equity with the pictures: it starts the check page's field.
    equity: Optional[Decimal] = None
    if end_equity.strip():
        try:
            equity = extraction.parse_typed_number(end_equity)
        except extraction.Unparseable:
            pass
        if equity is None or equity <= 0:
            errors.append("Enter your equity as a number, for example 101234.50, or leave it empty.")
    uploads = []
    if use_shared:  # files shared from the phone's share sheet, waiting on the server
        uploads = [services.Upload(name, data, kind) for name, data, kind in shared.read(sign_in_key(request))]
        if not uploads:
            errors.append("The files you shared are no longer here: they are kept for an hour. "
                          "Share them again, or choose them below.")
    uploads += [
        services.Upload(f.filename or "file", f.file.read(), f.content_type or "")
        for f in files if f.filename
    ]
    if not ctx.rules.app["recordings"] and any(services.is_recording(u) for u in uploads):
        errors.append("Recordings are turned off for now. Send pictures of the same screens.")
    if picture and player is not None:  # pictures sent before, taken from the player's memory
        for held in again_from(db, player, picture):
            try:
                uploads.append(services.Upload(held.filename or f"picture {held.id}{Path(held.stored_path).suffix}",
                                               storage.get(held.stored_path),
                                               services.MIME_BY_EXT.get(Path(held.stored_path).suffix, "")))
            except StorageError:
                errors.append("One of the earlier pictures is no longer in storage. Leave it out, or choose the file again.")
    if not uploads and not use_shared and not errors:
        errors.append("Choose your pictures: at least the History tab.")
    if errors:
        return submit_form(request, base, db, errors=errors, values=values, status_code=400)
    try:
        submission = services.store_submission(
            db, storage, gemini, player=player, week=week, end_equity=equity, settings=services.upload_settings(get_settings(), ctx.rules),
            notes="" if trading_day else notes.strip()[:500], uploads=uploads, groq=groq, mode=mode,
            day=trading_day, day_note=notes.strip()[:500] if trading_day else "",
            by=db.get(Player, viewer_of(request).id), guess_day=bool(day) and day_as_offered == day, save_when_clean=bool(save_when_clean),
        )
    except services.SubmissionError as exc:
        db.rollback()
        return submit_form(request, shell(db), db, errors=exc.messages, values=values, status_code=400)
    if use_shared:
        shared.drop(sign_in_key(request))
    # The captures are stored. Reading them is slow, so it happens in the
    # background while the confirmation page shows progress.
    if not services.reading_progress(submission).finished:
        jobs.start_reading(submission.id, storage, gemini, groq, after=finish_upload)
    else:
        finish_upload(db, submission.id)
    return RedirectResponse(f"/submit/{submission.id}/confirm", status_code=303)


def again_from(db: Session, player: Player, ids: Sequence[int]) -> list[StoredPicture]:
    """The player's own whole pictures with these ids, in the order they were asked for."""
    found = {p.id: p for p in db.scalars(select(StoredPicture).where(
        StoredPicture.id.in_(list(ids)[:20]), StoredPicture.player_id == player.id, StoredPicture.parent_id.is_(None)))}
    return [found[i] for i in dict.fromkeys(ids) if i in found]


def finish_upload(db: Session, submission_id: int) -> None:
    """Once an upload is read: put it on the day its orders say, and save it when the player asked for
    that and there is nothing to check. Whatever goes wrong, the check page is still there."""
    submission = db.get(Submission, submission_id)
    if submission is None:
        return
    try:
        before = standings_or_empty(db, submission.week)
        if services.after_reading(db, submission):
            alert_others(db, submission, before)
            challenge_pages.study_work(db, submission.player_id)()
    except Exception:
        db.rollback()
        push.log.exception("finishing upload %s", submission_id)


def saved_page(db: Session, submission: Submission) -> str:
    """The week page, saying what was just saved when that was moments ago."""
    where = f"/week/{submission.week.week_start}"
    stamp = submission.confirmed_at
    if stamp is None or not (submission.checks or {}).get("by_itself"):
        return where
    stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    if utcnow() - stamp > timedelta(minutes=30):
        return where
    day = services.upload_day(db, submission, submission.confirmed_batch)
    return f"{where}?saved={submission.player_id}{f'&day={day}' if day else ''}"


@app.post("/share")
def share_target(request: Request, files: list[UploadFile] = File(default=[])):
    """Where the phone's share sheet sends screenshots and recordings (Android, installed app)."""
    limit = get_settings().max_upload_mb * 1024 * 1024
    shared.hold(sign_in_key(request), [(f.filename, f.content_type or "", f.file) for f in files if f.filename], limit)
    return RedirectResponse("/submit", status_code=303)


@app.post("/share/clear")
def share_clear(request: Request):
    shared.drop(sign_in_key(request))
    return RedirectResponse("/submit", status_code=303)


@app.get("/share")
@app.get("/share/clear")
def share_get():
    return RedirectResponse("/submit", status_code=303)


# ---------------------------------------------------------------------------
# A player's own API keys, for when the shared readers are used up
# ---------------------------------------------------------------------------

def keys_page(request: Request, db: Session, *, note: str = "", error: str = "", provider: str = "", status_code=200):
    viewer = viewer_of(request)
    settings = get_settings()
    return render(request, "keys.html", {
        "shell": shell(db), "saved": keys.saved(db, viewer.id), "providers": keys.PROVIDERS,
        "where": keys.WHERE_TO_GET, "can_store": keys.can_store(settings),
        "models": {p: keys.server_model(p, settings) for p in keys.PROVIDERS},
        "note": note, "error": error, "error_for": provider,
        **reading_budget(request, db),
        "title": "Your keys",
    }, status_code=status_code)


@app.get("/keys", response_class=HTMLResponse)
def keys_get(request: Request, saved: str = "", removed: str = "", db: Session = Depends(get_db)):
    name = keys.PROVIDERS.get(saved or removed, "")
    note = (f"Your {name} key is saved. It reads only your own pictures, and only when today's shared readings are used up." if saved and name else
            f"Your {name} key is removed from the server." if removed and name else "")
    return keys_page(request, db, note=note)


@app.post("/keys/{provider}")
def keys_save(request: Request, provider: str, key: str = Form(""), db: Session = Depends(get_db)):
    if provider not in keys.PROVIDERS:
        raise HTTPException(404, "There is no such reader.")
    viewer = viewer_of(request)
    try:
        keys.save(db, viewer.id, provider, key, get_settings(), checker=key_checker)
    except keys.KeyProblem as exc:
        db.rollback()
        return keys_page(request, db, error=str(exc), provider=provider, status_code=400)
    activity.record("key-saved", request, player=viewer.id, name=viewer.name, reader=provider)
    return RedirectResponse(f"/keys?saved={provider}", status_code=303)


@app.post("/keys/{provider}/remove")
def keys_remove(request: Request, provider: str, db: Session = Depends(get_db)):
    if provider not in keys.PROVIDERS:
        raise HTTPException(404, "There is no such reader.")
    viewer = viewer_of(request)
    keys.remove(db, viewer.id, provider)
    activity.record("key-removed", request, player=viewer.id, name=viewer.name, reader=provider)
    return RedirectResponse(f"/keys?removed={provider}", status_code=303)


@app.get("/keys/{provider}")
@app.get("/keys/{provider}/remove")
def keys_form_get(provider: str):
    return RedirectResponse("/keys", status_code=303)


# The one small call that checks a pasted key; the page checker replaces it so no key leaves the machine.
key_checker = keys.check


# ---------------------------------------------------------------------------
# Feedback: to whoever runs the battle, with the AI's first read, by email
# ---------------------------------------------------------------------------

def feedback_page(request: Request, db: Session, *, error: str = "", values=None, sent: Optional[int] = None,
                  status_code: int = 200):
    viewer = viewer_of(request)
    entries = feedback.mine(db, viewer.id)
    waiting = {e.id for e in entries if feedback.still_reading(e)}
    return render(request, "feedback.html", {
        "shell": shell(db), "kinds": feedback.KINDS, "entries": entries, "error": error, "waiting": waiting,
        "values": values or {}, "sent": sent, "max_text": feedback.MAX_TEXT, "refresh": 4 if waiting else None,
        "title": "Feedback",
    }, status_code=status_code)


@app.get("/feedback", response_class=HTMLResponse)
def feedback_get(request: Request, sent: int = 0, page: str = "", db: Session = Depends(get_db)):
    return feedback_page(request, db, sent=sent or None, values={"page": page})


@app.post("/feedback")
def feedback_post(
    request: Request, kind: str = Form(""), text: str = Form(""), page: str = Form(""),
    db: Session = Depends(get_db), gemini: Optional[GeminiClient] = Depends(get_gemini),
    groq: Optional[GroqClient] = Depends(get_groq),
):
    viewer = viewer_of(request)
    try:
        entry = feedback.add(db, viewer.id, kind, text, page)
    except feedback.FeedbackProblem as exc:
        db.rollback()
        return feedback_page(request, db, error=str(exc), values={"kind": kind, "text": text, "page": page},
                             status_code=400)
    jobs.start_feedback(entry.id, gemini, groq, str(request.base_url) + "admin#feedback")
    return RedirectResponse(f"/feedback?sent={entry.id}", status_code=303)


def admin_feedback(db: Session, entry_id: int) -> Feedback:
    entry = db.get(Feedback, entry_id)
    if entry is None:
        raise HTTPException(404, "That feedback does not exist.")
    return entry


@app.post("/admin/feedback/{entry_id}/handled")
def admin_feedback_handled(request: Request, entry_id: int, db: Session = Depends(get_db)):
    require_admin(request)
    entry = admin_feedback(db, entry_id)
    entry.handled_at = None if entry.handled_at else utcnow()
    db.commit()
    return RedirectResponse(f"/admin/players#feedback-{entry_id}", status_code=303)


@app.post("/admin/feedback/{entry_id}/email")
def admin_feedback_email(request: Request, entry_id: int, db: Session = Depends(get_db)):
    require_admin(request)
    entry = admin_feedback(db, entry_id)
    failure = feedback.send(get_settings(), feedback.email_for(entry, entry.player, str(request.base_url) + "admin#feedback"))
    if failure:
        entry.email_error = failure[:300]
        db.commit()
        return admin_note(request, error=f"The email was not sent: {failure}.")
    entry.emailed_at, entry.email_error = utcnow(), ""
    db.commit()
    return admin_note(request, done="The feedback was emailed to you.")


@app.get("/admin/feedback/{entry_id}/handled")
@app.get("/admin/feedback/{entry_id}/email")
def admin_feedback_get(entry_id: int):
    return RedirectResponse("/admin/players#feedback", status_code=303)


@app.get("/install", response_class=HTMLResponse)
def install_page(request: Request):
    """How to put the app on a phone's home screen. Open without signing in: it is sent with the passcode."""
    return render(request, "install.html", {"title": "Install the app"})


# ---------------------------------------------------------------------------
# Appearance: kept on the device in two cookies, not on the account, and read
# here so the very first paint already has the chosen colours (no flash).
# ---------------------------------------------------------------------------

# Appearance, kept on the device in cookies. Each choice is a whitelist: the value is written
# into an attribute of <html>, so nothing else may pass. The first word of each is the default.
# "dark" is Graphite (the word predates the name, and devices already carry it).
THEME_NAMES = {"dark": "Graphite", "midnight": "Midnight", "espresso": "Espresso", "black": "Pure black", "light": "Light", "sand": "Sand", "system": "Match phone"}
THEMES = tuple(THEME_NAMES)
# A tinted theme is light or dark underneath: that word goes into data-theme, where every rule for
# light and dark already looks, and its own into data-tint. The colour is its page's (app.css), which
# the phone's status bar takes too.
TINTS = {"midnight": ("dark", "#0A1020"), "espresso": ("dark", "#15100D"), "sand": ("light", "#F5EEE2")}


def theme_base(theme: str) -> str:
    """dark, black, light or system."""
    return TINTS[theme][0] if theme in TINTS else theme


# The words stay as devices already carry them; the names are what Appearance shows (2026-12-20:
# blue is Ocean, green Emerald, orange became a coral, pink is Rose; teal, sky and amber are new).
ACCENT_NAMES = {"blue": "Ocean", "sky": "Sky", "teal": "Teal", "green": "Emerald", "olive": "Olive", "amber": "Amber",
                "orange": "Coral", "crimson": "Crimson", "pink": "Rose", "violet": "Violet", "indigo": "Indigo", "graphite": "Graphite"}
ACCENTS = tuple(ACCENT_NAMES)
TEXT_SIZES = ("standard", "large", "larger")
TEXT_NAMES = {"standard": "Standard", "large": "Large", "larger": "Larger"}
MOTIONS = ("system", "reduced")           # system follows the phone's "reduce motion"
STYLES = ("glass", "clean", "larp")       # Glass: see-through layers; LARP: a trading terminal (app.css, 9)
STYLE_NAMES = {"glass": "Glass", "clean": "Clean", "larp": "LARP"}
STYLE_ABOUT = {"glass": "See-through layers over the two players' light", "clean": "The same layout, solid",
               "larp": "A working trading desk with a command line"}
BARS = ("solid", "glass")                 # glass: frosted top bar and floating tab bar
BAR_NAMES = {"solid": "Solid", "glass": "Frosted"}
DENSITIES = ("comfortable", "compact")
DENSITY_NAMES = {"comfortable": "Comfortable", "compact": "Compact"}
STARTS = ("week", "submit", "challenge", "breakdown", "history", "desk")   # the page the app opens on
START_NAMES = {"week": "This week", "submit": "Submit", "challenge": "Challenge", "breakdown": "Breakdown", "history": "History", "desk": "Desk"}
# LARP's own four: whose colours the terminal has, its letters, its frames, what lies behind them.
# A widget shown as terminal output takes the colours in every style (app.css, 9).
FACES = {"mono": "Monospaced", "mixed": "Mixed"}
FRAMES = {"panes": "Panes", "boxes": "Boxes", "rules": "Lines"}
SCREENS = {"grid": "Grid", "plain": "Plain", "scan": "Scan lines"}
START_PATHS = {"week": "/", "submit": "/submit", "challenge": "/challenges", "breakdown": "/breakdown", "history": "/history", "desk": "/desk"}
# The Home Screen icon (scripts/make_icons.py): six colourings of the two bars, and two other marks.
ICON_NAMES = {"graphite": "Graphite", "glass": "Glass", "light": "Light", "mono": "Mono",
              "midnight": "Midnight", "sand": "Sand", "line": "Line", "terminal": "Terminal"}
ICONS = tuple(ICON_NAMES)
APPEARANCE = {"theme": ("tb-theme", THEMES), "accent": ("tb-accent", ACCENTS),
              "text": ("tb-text", TEXT_SIZES), "motion": ("tb-motion", MOTIONS),
              "style": ("tb-style", STYLES), "glass": ("tb-glass", BARS),
              "density": ("tb-density", DENSITIES), "start": ("tb-start", STARTS),
              "icon": ("tb-icon", ICONS), "icons": ("tb-icons", tuple(icons.FAMILIES)),
              "term": ("tb-term", tuple(TERMS)), "face": ("tb-face", tuple(FACES)),
              "frame": ("tb-frame", tuple(FRAMES)), "screen": ("tb-screen", tuple(SCREENS))}


def android_icon_link(icon: str) -> str:
    """The intent link that asks the Android app to switch its launcher icon (IconActivity.kt).
    Chrome hands it to that package only. Appearance shows it only where Chrome says the app is
    on the phone (app.js appOnPhone), and app.js rewrites the style as another icon is picked."""
    from app import widget
    return f"intent://icon?style={icon}#Intent;scheme={widget.ANDROID_SCHEME};package={widget.ANDROID_PACKAGE};end"


def icon_file(icon: str) -> str:
    """The 180px Home Screen icon for a style: Graphite is the app's own icon-180.png."""
    return "icon-180.png" if icon == ICONS[0] else f"icon-180-{icon}.png"
# Presets: a whole look in one tap. They set the theme, style, bars and spacing, and leave the
# choices that are about the person (accent, text size, motion, first tab) as they are.
PRESETS = {
    "standard": {"label": "Standard", "about": "Glass on Graphite",
                 "look": {"theme": "dark", "style": "glass", "glass": "solid", "density": "comfortable"}},
    "mist": {"label": "Mist", "about": "Glass on light",
             "look": {"theme": "light", "style": "glass", "glass": "solid", "density": "comfortable"}},
    "midnight": {"label": "Midnight", "about": "Glass on deep blue",
                 "look": {"theme": "midnight", "style": "glass", "glass": "solid", "density": "comfortable"}},
    "paper": {"label": "Paper", "about": "Clean on light",
              "look": {"theme": "light", "style": "clean", "glass": "solid", "density": "comfortable"}},
    "solid": {"label": "Solid", "about": "Clean on Graphite",
              "look": {"theme": "dark", "style": "clean", "glass": "solid", "density": "comfortable"}},
    "espresso": {"label": "Espresso", "about": "Clean on dark roast",
                 "look": {"theme": "espresso", "style": "clean", "glass": "solid", "density": "comfortable"}},
    "sand": {"label": "Sand", "about": "Clean on warm paper",
             "look": {"theme": "sand", "style": "clean", "glass": "solid", "density": "comfortable"}},
    "terminal": {"label": "Terminal", "about": "LARP on pure black",
                 "look": {"theme": "black", "style": "larp", "glass": "solid", "density": "compact",
                          "term": "slate", "face": "mixed", "frame": "panes", "screen": "grid"}},
    "console": {"label": "Console", "about": "LARP on paper white",
                "look": {"theme": "light", "style": "larp", "glass": "solid", "density": "compact",
                         "term": "slate", "face": "mono", "frame": "boxes", "screen": "plain"}},
    "amber": {"label": "Amber", "about": "An old monitor",
              "look": {"theme": "dark", "style": "larp", "glass": "solid", "density": "compact",
                       "term": "amber", "face": "mono", "frame": "boxes", "screen": "scan"}},
    "phosphor": {"label": "Phosphor", "about": "Green on black",
                 "look": {"theme": "black", "style": "larp", "glass": "solid", "density": "compact",
                          "term": "green", "face": "mono", "frame": "rules", "screen": "scan"}},
    "floor": {"label": "Trading floor", "about": "Navy, in panes",
              "look": {"theme": "dark", "style": "larp", "glass": "solid", "density": "compact",
                       "term": "navy", "face": "mono", "frame": "panes", "screen": "plain"}},
}
# The status bar and the Android task switcher take the page's own colour in each style, and in
# LARP that of the terminal.
BAR_COLOURS = {"clean": ("#F2F2F7", "#0B0B0D"), "larp": ("#EEF1F4", "#06080B"), "glass": ("#ECEEF2", "#0B0B0D"),
               "amber": ("#F4EDE0", "#0B0804"), "green": ("#ECF3EE", "#040A07"), "navy": ("#EBF0F9", "#050A18")}


def bar_colours(look: dict) -> tuple[str, str]:
    """(on a light page, on a dark one)."""
    if look["style"] != "larp" and look["theme"] in TINTS:
        return (TINTS[look["theme"]][1],) * 2
    return BAR_COLOURS[look["term"] if look["style"] == "larp" and look["term"] in BAR_COLOURS else look["style"]]



# Reset to default on Appearance: the look. Where the app opens and its Home Screen icon are left alone.
RESET_KEYS = ("theme", "accent", "icons", "text", "motion", "style", "glass", "density", "term", "face", "frame", "screen")
APPEARANCE_MAX_AGE = 400 * 24 * 3600      # the longest a browser keeps a cookie


_starting_look: dict = {}  # what the admin set for devices that have not chosen; kept so no page asks twice


def starting_look() -> dict:
    """Style, theme and accent for a device without a choice of its own. The sign-in page has no
    shell to read them from, so the first page after a start asks the database once."""
    if "look" not in _starting_look:
        try:
            with new_session() as db:
                rules = control.rules(db)
            _starting_look.update(look=rules.look, for_all=rules.app["look_all"])
        except (DBAPIError, ConfigError):
            return {}
    return _starting_look["look"]


def one_look(request: Request) -> bool:
    """Whether the admin gave every player the same style, theme and accent. The admin keeps their own."""
    starting_look()
    if not _starting_look.get("for_all"):
        return False
    viewer = viewer_of(request)
    return viewer is None or not viewer.is_admin


def appearance_of(request: Request) -> dict:
    """The device's choice, or the defaults. Only known words pass: the value lands in an attribute."""
    look, fixed = {}, one_look(request)
    for key, (cookie, allowed) in APPEARANCE.items():
        value = "" if fixed and key in control.LOOK_KEYS else request.cookies.get(cookie, "")
        value = value or (starting_look().get(key, "") if key in control.LOOK_KEYS else "")
        look[key] = value if value in allowed else allowed[0]
    return look


def appearance_summary(look: dict) -> str:
    """The Settings row's value: "Graphite, Ocean", with the style, frosted bars and text size when chosen."""
    words = [THEME_NAMES[look["theme"]]]
    if look.get("style", STYLES[0]) != STYLES[0]:
        words.append(STYLE_NAMES[look["style"]])
    if look.get("glass") == BARS[1] and look.get("style") != "glass":  # the Glass style has frosted bars anyway
        words.append("Frosted bars")
    words.append(ACCENT_NAMES[look["accent"]])
    if look["text"] != TEXT_SIZES[0]:
        words.append(TEXT_NAMES[look["text"]] + " text")
    return ", ".join(words)


templates.env.globals["appearance"] = appearance_of
templates.env.globals["icon_file"] = icon_file
templates.env.globals["icon"] = icons.icon
templates.env.globals["theme_base"] = theme_base
templates.env.globals["bar_colours"] = bar_colours


def glass_light(shell_data: Optional[dict], me: Optional[auth.Viewer]) -> list[tuple[str, str]]:
    """Whose colours light the Glass page: the two rivals', on the sides the scoreboard has them.
    With more players it is the reader's own colour; signed out it stays neutral."""
    if not shell_data or not me:
        return []
    players = [player for player, _ in shell_data["record"]]
    if len(players) == 2:
        return [(side, present.player_token(p.accent_color)) for side, p in zip(("left", "right"), players)]
    return [("left", present.player_token(p.accent_color)) for p in players if p.id == me.id]


templates.env.globals["glass_light"] = glass_light


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, db: Session = Depends(get_db)):
    """One place for everything that is not a week: this device, your account, the admin's pages, help."""
    return render(request, "settings.html", {
        "shell": shell(db), "title": "You", "summary": appearance_summary(appearance_of(request)),
        "note": take_admin_note(request) if viewer_of(request).is_admin or as_player(request) else {},
    })


@app.get("/appearance", response_class=HTMLResponse)
def appearance_page(request: Request, saved: int = 0, db: Session = Depends(get_db)):
    """Theme, accent colour, text size and motion. A page of the app, though the choice is the device's."""
    look = appearance_of(request)
    preset = next((key for key, p in PRESETS.items() if all(look[k] == v for k, v in p["look"].items())), "")
    base = shell(db)
    # The live preview draws this week's real scoreboard in the chosen look.
    detail = services.week_detail(db, base["data"], base["ctx"].current) if base else None
    return render(request, "appearance.html", {
        "shell": base, "title": "Appearance", "look": look, "saved": bool(saved), "detail": detail, "fixed": one_look(request),
        "defaults": {key: allowed[0] for key, (_, allowed) in APPEARANCE.items()},
        "style_about": STYLE_ABOUT,
        "terminal": (("term", "Colours", TERMS), ("face", "Letters", FACES), ("frame", "Frames", FRAMES), ("screen", "Background", SCREENS)),
        "reset_keys": RESET_KEYS, "themes": THEME_NAMES, "accents": ACCENT_NAMES, "text_sizes": TEXT_NAMES, "styles": STYLE_NAMES,
        "bars": BAR_NAMES, "densities": DENSITY_NAMES, "starts": START_NAMES, "presets": PRESETS, "preset": preset,
        "app_icons": {key: (name, icon_file(key)) for key, name in ICON_NAMES.items()}, "families": icons.FAMILIES,
        "android_icon": android_icon_link(look["icon"]),
    })


@app.post("/appearance")
def appearance_save(request: Request, theme: str = Form(""), accent: str = Form(""), text: str = Form(""),
                    motion: str = Form(""), style: str = Form(""), glass: str = Form(""),
                    density: str = Form(""), start: str = Form(""), icon: str = Form(""), family: str = Form("", alias="icons"),
                    term: str = Form(""), face: str = Form(""), frame: str = Form(""), screen: str = Form(""),
                    preset: str = Form(""), reset: str = Form("")):
    # Without JavaScript the form posts here; with it, app.js sets the same cookies as you tap.
    response = RedirectResponse("/appearance?saved=1", status_code=303)
    chosen = {"theme": theme, "accent": accent, "text": text, "motion": motion, "style": style, "glass": glass,
              "density": density, "start": start, "icon": icon, "icons": family, "term": term, "face": face, "frame": frame, "screen": screen}
    if reset == "1":  # Reset to default: the look goes back to its first words; the first tab and icon stay
        chosen.update({key: APPEARANCE[key][1][0] for key in RESET_KEYS})
    elif preset in PRESETS:  # a preset button sends its name; its look wins over the radios sent with it
        chosen.update(PRESETS[preset]["look"])
    for key, (cookie, allowed) in APPEARANCE.items():
        if chosen[key] in allowed:
            response.set_cookie(cookie, chosen[key], max_age=APPEARANCE_MAX_AGE, path="/", samesite="lax",
                                secure=request.url.scheme == "https")
    return response


# ---------------------------------------------------------------------------
# Push alerts (app/push.py)
# ---------------------------------------------------------------------------

ALERT_NOTES = {
    "on": ("Turned on. To see how an alert looks, send yourself a test at the bottom of this page.", True),
    "off": ("Turned off here. Your other devices keep their alerts.", True),
    "saved": ("Your choices are saved. They apply to every device you turned alerts on.", True),
    "sent": ("A test alert is on its way to your devices. It may take a few seconds.", True),
    "none": ("No device of yours takes alerts yet. Turn them on above first.", False),
    "failed": ("The push service did not take the test alert. Turn alerts off and on again on that device.", False),
    "wait": ("A test alert went out a moment ago. Try again in a few seconds.", False),
}
_last_test: dict[int, float] = {}
TEST_EVERY_SECONDS = 20


def alerts_page(request: Request, db: Session, note: str = "", status_code: int = 200):
    viewer = viewer_of(request)
    player = db.get(Player, viewer.id)
    text, ok = ALERT_NOTES.get(note, ("", True))
    return render(request, "alerts.html", {
        "shell": shell(db), "title": "Alerts", "kinds": push.KINDS, "off": push.turned_off(player),
        "devices": len(push.devices(db, viewer.id)), "public_key": push.public_key(db),
        "note": text, "note_ok": ok, "on_iphone": widget.on_iphone(request.headers.get("user-agent", "")),
    }, status_code=status_code)


@app.get("/alerts", response_class=HTMLResponse)
def alerts_get(request: Request, note: str = "", db: Session = Depends(get_db)):
    """Turn alerts on for this device (a tap: the browser asks for permission), and choose which come."""
    return alerts_page(request, db, note=note if note in ALERT_NOTES else "")


@app.post("/alerts")
async def alerts_save(request: Request, db: Session = Depends(get_db)):
    viewer = viewer_of(request)
    posted = await request.form()
    chosen = [value for value in posted.getlist("on") if isinstance(value, str) and value in push.KINDS]
    await run_in_threadpool(lambda: push.save_choices(db, db.get(Player, viewer.id), chosen))
    return RedirectResponse("/alerts?note=saved", status_code=303)


@app.post("/alerts/subscribe")
async def alerts_subscribe(request: Request, db: Session = Depends(get_db)):
    """The browser's subscription for this device, sent by app.js after the permission tap."""
    viewer = viewer_of(request)
    try:
        data = await request.json()
    except ValueError:
        data = None
    found = push.parse_subscription(data)
    if found is None:
        return JSONResponse({"ok": False}, status_code=400)
    # Every visit to Alerts sends this device's subscription again; only a new one is stored and logged.
    if await run_in_threadpool(push.known, db, viewer.id, *found):
        return JSONResponse({"ok": True, "new": False})
    await run_in_threadpool(push.subscribe, db, viewer.id, *found, request.headers.get("user-agent", ""))
    activity.record("alerts-on", request, player=viewer.id, name=viewer.name)
    return JSONResponse({"ok": True, "new": True})


@app.post("/alerts/unsubscribe")
async def alerts_unsubscribe(request: Request, db: Session = Depends(get_db)):
    viewer = viewer_of(request)
    try:
        data = await request.json()
    except ValueError:
        data = None
    endpoint = data.get("endpoint") if isinstance(data, dict) else None
    if not isinstance(endpoint, str) or len(endpoint) > 800:
        return JSONResponse({"ok": False}, status_code=400)
    if await run_in_threadpool(push.unsubscribe, db, viewer.id, endpoint):
        activity.record("alerts-off", request, player=viewer.id, name=viewer.name)
    return JSONResponse({"ok": True})


@app.post("/alerts/test")
def alerts_test(request: Request, db: Session = Depends(get_db)):
    """One alert to every device of this player, sent while the page waits, so the answer can say how it went."""
    viewer = viewer_of(request)
    now = time.monotonic()
    if now - _last_test.get(viewer.id, -TEST_EVERY_SECONDS) < TEST_EVERY_SECONDS:
        return RedirectResponse("/alerts?note=wait", status_code=303)
    alert = push.Alert("test", "Alerts are on", "This is how TradeBattle alerts look on this device.",
                       "/alerts", "test", ttl=600)
    subs = push.devices(db, viewer.id)
    if not subs:
        return RedirectResponse("/alerts?note=none", status_code=303)
    _last_test[viewer.id] = now
    items = [push.Delivery(s.endpoint, s.p256dh, s.auth, alert) for s in subs]
    statuses = push.deliver(items, push.server_key(db), lambda: contextlib.nullcontext(db))
    delivered = any(200 <= status < 300 for status in statuses.values())
    return RedirectResponse("/alerts?note=" + ("sent" if delivered else "failed"), status_code=303)


@app.get("/alerts/subscribe")
@app.get("/alerts/unsubscribe")
@app.get("/alerts/test")
def alerts_form_get():
    return RedirectResponse("/alerts", status_code=303)


# ---------------------------------------------------------------------------
# The Android home-screen widget (app/widget.py, android/)
# ---------------------------------------------------------------------------

def widget_page(request: Request, db: Session, *, new_key: str = "", ios_script: str = "", note: str = "",
                note_ok: bool = True, pairing_word: str = "", status_code: int = 200):
    viewer = viewer_of(request)
    if pairing_word:
        request.state.form_to_app = True  # the connect form redirects to the app's intent link
    return render(request, "widget.html", {
        "shell": shell(db), "key": widget.current(db, viewer.id), "new_key": new_key, "ios_script": ios_script,
        "note": note, "note_ok": note_ok, "pairing_word": pairing_word, "title": "Home-screen widget",
        "on_iphone": widget.on_iphone(request.headers.get("user-agent", "")),
        "scriptable_url": widget.SCRIPTABLE_URL,
    }, status_code=status_code)


@app.get("/widget", response_class=HTMLResponse)
def widget_get(request: Request, removed: int = 0, connected: int = 0, connect: str = "",
               pairing: str = Query("", alias="app"),
               db: Session = Depends(get_db)):
    """?app=<pairing word>: opened by a tap on a widget without a key (android/), which shows the one-tap
    connect button. ?connected=1: the app took the key. ?connect=failed: the app did not open."""
    note, note_ok = "", True
    if removed:
        note = "Your widget key is removed. A widget still using it stops updating."
    elif connected:
        note = "The widget on this phone is connected. It shows this week within a minute."
    elif connect == "failed":
        note, note_ok = "The app did not open, so no widget is connected. Make a key below and paste it in.", False
    word = pairing if widget.valid_pairing_word(pairing) else ""
    return widget_page(request, db, note=note, note_ok=note_ok, pairing_word=word)


@app.post("/widget/connect")
def widget_connect(request: Request, word: str = Form(""), db: Session = Depends(get_db)):
    """One tap from the app: makes a key and hands it straight to the app on this phone, through an
    intent link only that app can receive (app/widget.py). The key is in no page and no site address."""
    viewer = viewer_of(request)
    if not widget.valid_pairing_word(word):
        return RedirectResponse("/widget", status_code=303)
    token = widget.create(db, viewer.id)
    activity.record("widget-key-connected", request, player=viewer.id, name=viewer.name)
    fallback = str(request.base_url) + "widget?connect=failed"
    return RedirectResponse(widget.connect_link(token, word, fallback), status_code=303,
                            headers={"Cache-Control": "no-store"})


@app.post("/widget/key", response_class=HTMLResponse)
def widget_key_make(request: Request, db: Session = Depends(get_db)):
    """The key is shown in this response only (never in an address), and the page is not cached."""
    viewer = viewer_of(request)
    token = widget.create(db, viewer.id)
    activity.record("widget-key-made", request, player=viewer.id, name=viewer.name)
    return widget_page(request, db, new_key=token)


@app.post("/widget/iphone", response_class=HTMLResponse)
def widget_iphone(request: Request, db: Session = Depends(get_db)):
    """The iPhone widget: a Scriptable script with a new key written in. Like the key alone, it is in
    this response only (never in an address), and the page is not cached."""
    viewer = viewer_of(request)
    token = widget.create(db, viewer.id)
    activity.record("widget-key-made", request, player=viewer.id, name=viewer.name, phone="iphone")
    return widget_page(request, db, ios_script=widget.ios_script(str(request.base_url), token))


@app.post("/widget/key/remove")
def widget_key_remove(request: Request, db: Session = Depends(get_db)):
    viewer = viewer_of(request)
    if widget.revoke(db, viewer.id):
        activity.record("widget-key-removed", request, player=viewer.id, name=viewer.name)
    return RedirectResponse("/widget?removed=1", status_code=303)


@app.get("/widget/key")
@app.get("/widget/iphone")
@app.get("/widget/key/remove")
@app.get("/widget/connect")
def widget_key_form_get():
    return RedirectResponse("/widget", status_code=303)


def widget_status(detail) -> str:
    """The scoreboard's one-line status ("Sam leads by 0.52 percentage points"), as plain text."""
    return templates.env.get_template("_macros.html").module.week_status(detail).unescape()


def widget_answer(body: dict, status_code: int = 200, **headers: str) -> JSONResponse:
    return JSONResponse(body, status_code=status_code, headers={"Cache-Control": "no-store", **headers})


@app.get("/widget.json")
def widget_json(request: Request):
    """This week's scores for the widget. Opened by a widget key in the Authorization header
    (never in the address, which would end up in logs), not by the sign-in cookie."""
    address = client_key(request)
    wait = widget.throttle.blocked_for(address)
    if wait:
        return widget_answer({"error": "Too many wrong widget keys. Try again later."}, 429, **{"Retry-After": str(wait)})
    token = widget.bearer(request.headers.get("authorization", ""))
    if not token:
        return widget_answer({"error": "This needs a widget key: make one on the Widget page."}, 401,
                             **{"WWW-Authenticate": "Bearer"})
    try:
        with new_session() as db:
            player = widget.player_for(db, token, services.monday_of(services.today()))
            if player is None:
                widget.throttle.failed(address)
                activity.record("widget-key-refused", request)
                return widget_answer({"error": "This widget key does not work any more. Make a new one on the "
                                               "Widget page."}, 401, **{"WWW-Authenticate": "Bearer"})
            base = shell(db)
            if base is None:
                return widget_answer({"error": "The battle is not set up yet."}, 503)
            if base["ctx"].rules.app["closed"] and not player.is_admin:
                return widget_answer({"error": "The app is closed for now."}, 503)
            detail = services.week_detail(db, base["data"], base["ctx"].current)
            own = Desk(db, base, player) if base["ctx"].rules.has("desk", player.id) or player.is_admin else None
            vote, status = base["vote"], widget_status(detail)
            if vote is not None and vote.owes(player.id):  # theirs to do, so it stands in for who leads
                status = f"Vote for week {vote.number}, until {present.weekday_time(vote.closes, services.app_tz(), services.now())}"
            body = widget.payload(base, detail, player.id, status, datetime.now(timezone.utc), own)
    except (DBAPIError, ConfigError):
        return widget_answer({"error": "The database did not answer. The widget tries again later."}, 503)
    return widget_answer(body)


@app.get("/.well-known/assetlinks.json")
def asset_links():
    """Lets the Android app (android/) show this site full screen, without Chrome's address bar."""
    return JSONResponse(widget.asset_links(), headers={"Cache-Control": "public, max-age=3600"})


def db_of(row) -> Session:
    """The session a loaded row belongs to, for a lookup that needs it."""
    return sa_object_session(row)


def load_submission(db: Session, submission_id: int) -> Submission:
    submission = db.get(Submission, submission_id)
    if submission is None:
        raise HTTPException(404, "That submission does not exist.")
    must_show(db, submission.week)
    return submission


def load_draft(db: Session, submission_id: int, account: str = ""):
    submission = load_submission(db, submission_id)
    return submission, services.build_draft(submission, submission.week, account)


def reading_page(request: Request, base: dict, submission: Submission, progress: services.ReadingProgress):
    return render(request, "reading.html", {
        "shell": base, "submission": submission, "progress": progress,
        "refresh": 3 if progress.state == "running" else None,
        "week_number": base["ctx"].number(submission.week),
        "upload_day": services.upload_day(db_of(submission), submission, submission.latest_batch or 1),
        "title": "Reading pictures",
    })


@app.post("/submit/{submission_id}/read")
def read_again(
    request: Request, submission_id: int, again: str = Form(""), db: Session = Depends(get_db),
    gemini: Optional[GeminiClient] = Depends(get_gemini), groq: Optional[GroqClient] = Depends(get_groq),
):
    """Read whatever is still unread; with `again`, also what an older instruction read or no reader
    could. Only ever started by the player pressing the button."""
    submission = load_submission(db, submission_id)
    require_owner(request, submission.player_id)
    if submission.pending and not jobs.is_running(submission.id):
        # The old readings go only when there are readings left to replace them with.
        if again and enough_readings(reading_budget(request, db), len(services.outdated_captures(submission))):
            services.forget_readings(db, submission)
        if not services.reading_progress(submission, job_alive=False).finished:
            services.set_reading(db, submission, "running")
            jobs.start_reading(submission.id, get_storage(), gemini, groq, after=finish_upload)
    return RedirectResponse(f"/submit/{submission.id}/confirm", status_code=303)


@app.post("/submit/{submission_id}/discard")
def discard_upload(request: Request, submission_id: int, db: Session = Depends(get_db)):
    """Throw away the upload waiting to be confirmed. Days already confirmed stay."""
    submission = load_submission(db, submission_id)
    require_owner(request, submission.player_id)
    week_start = submission.week.week_start
    if not submission.pending:
        return RedirectResponse(f"/week/{week_start}", status_code=303)
    if jobs.is_running(submission.id):
        return RedirectResponse(f"/submit/{submission.id}/confirm", status_code=303)  # let the reading finish first
    player_id = submission.player_id
    if services.discard_pending(db, get_storage(), submission):
        return RedirectResponse(f"/week/{week_start}", status_code=303)
    return RedirectResponse(f"/submit?player={player_id}&week={week_start}", status_code=303)


def enough_readings(budget: dict, pictures: int) -> bool:
    return bool(budget["own_keys"]) or budget["calls_left"] >= 2 * pictures


def confirm_page(
    request, base, submission, draft, view, *, evaluation=None, needs_ack=False, errors=None, status_code=200,
    start_value=None, start_worked_out=False, start_suggested=None,
):
    db = db_of(submission)
    read = draft.equity.value if draft.equity is not None and not draft.equity.flagged else None
    account = read or services.start_of_week_equity(db, submission.player, submission.week)
    outdated = len(services.outdated_captures(submission))
    budget = reading_budget(request, db)
    return render(request, "confirm.html", {
        "shell": base, "submission": submission, "draft": draft, "view": view,
        "evaluation": evaluation, "needs_ack": needs_ack,
        "has_errors": bool(errors), "form_error": (errors or {}).get("_form", ""),
        "labels": services.FIELD_LABELS,
        "upload_notes": (submission.checks or {}).get("upload_warnings", []),
        "week_number": base["ctx"].number(submission.week),
        "upload_day": services.upload_day(db, submission, submission.latest_batch or 1),
        "plans": [(plan, services.plan_checks(plan, account)) for plan in draft.plans],
        "start_value": start_value, "start_worked_out": start_worked_out, "start_suggested": start_suggested,
        "outdated": outdated, "can_read_again": enough_readings(budget, outdated), **budget,
        "start_error": (errors or {}).get("start_equity", ""),
        "other_day": services.day_in_pictures(draft, submission),
        "outside": market_pages.rows_note(base, submission.week, [row.accepted("symbol") or "" for row in draft.rows]),
        "title": "Check the day",
    }, status_code=status_code)


@app.get("/submit/{submission_id}/confirm", response_class=HTMLResponse)
def confirm_get(request: Request, submission_id: int, account: str = "", db: Session = Depends(get_db)):
    base = shell(db)
    if base is None:
        return not_seeded(request)
    submission = load_submission(db, submission_id)
    if not submission.pending:
        return RedirectResponse(saved_page(db, submission), status_code=303)
    require_owner(request, submission.player_id)
    progress = services.reading_progress(submission, job_alive=jobs.is_running(submission.id))
    if progress.finished and jobs.is_running(submission.id):  # read, and about to be put away by the job
        progress = replace(progress, state="running", note="Checking the figures against each other.")
    if not progress.finished:
        return reading_page(request, base, submission, progress)
    draft = services.build_draft(submission, submission.week, account)
    view = services.build_confirm_view(draft, submission)
    evaluation = None
    offer_start = services.needs_start_balance(db, submission)
    start = Decimal(submission.player.start_equity)
    worked_out = False
    if view.flagged_total == 0 and not draft.unread:
        # Nothing to confirm cell by cell, so the cross-checks can already be shown.
        form = {cell.name: cell.value for row in view.rows for cell in row.cells}
        form["end_equity"] = view.equity.value
        parsed = services.parse_confirmation(draft, form, submission.week)
        if not parsed.errors:
            evaluation = services.evaluate(db, submission.player, submission.week, parsed.rows, parsed.end_equity)
            suggested = services.worked_out_start(evaluation, parsed.end_equity) if offer_start else None
            if suggested is not None and suggested != start:
                start, worked_out = suggested, True
                evaluation = services.evaluate(
                    db, submission.player, submission.week, parsed.rows, parsed.end_equity, start,
                )
    return confirm_page(request, base, submission, draft, view, evaluation=evaluation,
                        needs_ack=bool(evaluation and not evaluation.clean),
                        start_value=services.format_money(start) if offer_start else None,
                        start_worked_out=worked_out)


def _confirm_post(request: Request, submission_id: int, form: dict, db: Session):
    base = shell(db)
    if base is None:
        return not_seeded(request)
    submission, draft = load_draft(db, submission_id, str(form.get("account", "")))
    if not submission.pending:
        return RedirectResponse(f"/week/{submission.week.week_start}", status_code=303)
    require_owner(request, submission.player_id)
    may_send(request, base["ctx"], submission.player_id)
    progress = services.reading_progress(submission, job_alive=jobs.is_running(submission.id))
    if not progress.finished:
        return reading_page(request, base, submission, progress)
    offer_start = services.needs_start_balance(db, submission)
    if not offer_start:
        form.pop("start_equity", None)  # the start is fixed once an equity is saved
    start_value = form.get("start_equity", "") if offer_start else None
    parsed = services.parse_confirmation(draft, form, submission.week)
    if parsed.errors:
        view = services.build_confirm_view(draft, submission, form, parsed.errors)
        return confirm_page(request, base, submission, draft, view, errors=parsed.errors, status_code=400,
                            start_value=start_value)
    evaluation = services.evaluate(
        db, submission.player, submission.week, parsed.rows, parsed.end_equity, parsed.start_equity,
    )
    if offer_start and not evaluation.adds_up and not form.get("accept_gap"):
        # The page could not work the balance out while cells were in doubt; now it can. Only when it
        # settles everything, and only filled in: the player presses Save again.
        suggested = services.worked_out_start(evaluation, parsed.end_equity)
        if suggested is not None:
            settled = services.evaluate(
                db, submission.player, submission.week, parsed.rows, parsed.end_equity, suggested,
            )
            if settled.clean:
                view = services.build_confirm_view(draft, submission, form)
                return confirm_page(request, base, submission, draft, view, evaluation=settled,
                                    start_value=services.format_money(suggested), start_worked_out=True,
                                    start_suggested=suggested)
    if not evaluation.clean and not form.get("accept_gap"):
        view = services.build_confirm_view(draft, submission, form)
        return confirm_page(request, base, submission, draft, view, evaluation=evaluation, needs_ack=True,
                            start_value=start_value)
    before = standings_or_empty(db, submission.week)
    services.confirm_submission(db, submission, draft, parsed, evaluation)
    market_pages.save_answers(db, base, submission.week, submission.player, form)
    alert_others(db, submission, before)
    saved_day = services.upload_day(db, submission, submission.confirmed_batch)
    suffix = f"&day={saved_day}" if saved_day else ""
    # New trades: look again at what they mean for the player's challenges, once the page is on its way.
    return RedirectResponse(f"/week/{submission.week.week_start}?saved={submission.player_id}{suffix}", status_code=303,
                            background=BackgroundTask(challenge_pages.study_work(db, submission.player_id)))


def standings_or_empty(db: Session, week: Week) -> dict:
    try:
        return push.standings(db, week)
    except Exception:  # alerts never stand in the way of saving a week
        db.rollback()
        push.log.exception("standings before a confirmation")
        return {}


def alert_others(db: Session, submission: Submission, before: dict) -> None:
    """Push alerts to the other players (app/push.py): who saved what, who passed whom."""
    try:
        push.dispatch(db, push.after_confirm(db, submission, before))
    except Exception:
        db.rollback()
        push.log.exception("alerts after a confirmation")


@app.post("/submit/{submission_id}/confirm")
async def confirm_post(request: Request, submission_id: int, db: Session = Depends(get_db)):
    posted = await request.form()
    form = {key: value for key, value in posted.items() if isinstance(value, str)}
    return await run_in_threadpool(_confirm_post, request, submission_id, form, db)


@app.get("/capture/{capture_id}")
def capture_file(
    request: Request, capture_id: int, db: Session = Depends(get_db), storage: Storage = Depends(storage_dependency),
):
    capture = db.get(Capture, capture_id)
    if capture is None:
        raise HTTPException(404, "That picture does not exist.")
    must_show(db, capture.submission.week)
    if (capture.batch or 1) > (capture.submission.confirmed_batch or 0):  # confirmed captures back up the week page, for everyone
        require_owner(request, capture.submission.player_id)
    try:
        data = storage.get(capture.stored_path)
    except StorageError as exc:
        raise HTTPException(404, "The picture file is no longer in storage.") from exc
    media_type = services.MIME_BY_EXT.get(Path(capture.stored_path).suffix, "application/octet-stream")
    return Response(data, media_type=media_type, headers={"Cache-Control": "private, max-age=86400"})


# ---------------------------------------------------------------------------
# Days: each player's week, day by day
# ---------------------------------------------------------------------------

def picked_day(value: str) -> Optional[date]:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@app.get("/days", response_class=HTMLResponse)
def days_page(
    request: Request, week: str = "", on: str = "", player: str = "", saved: str = "", note: str = "",
    corrected: str = "", problem: str = "", db: Session = Depends(get_db),
):
    """Who sent which day: every player's week at a glance, and one player's days with their pictures."""
    base = shell(db)
    if base is None:
        return not_seeded(request)
    ctx = base["ctx"]
    shown = None
    if on_day := picked_day(on):
        shown = services.week_of_day(ctx, on_day)
    elif week:
        shown = find_week(base, week)
    shown = shown or ctx.current
    open_ids = {w.id for w in services.submittable_weeks(ctx)}
    roster = ctx.roster(shown)
    boards = []
    for person in roster:
        submission = db.scalar(select(Submission).where(Submission.player_id == person.id, Submission.week_id == shown.id))
        days = services.player_days(db, person, shown, submission, open_for_late=shown.id in open_ids)
        weekdays = [d for d in days if d.expected]
        boards.append({
            "player": person, "days": days,
            "sent": sum(1 for d in weekdays if d.done), "due": sum(1 for d in weekdays if d.day <= services.today()),
        })
    viewer = viewer_of(request)
    focus = next((b for b in boards if str(b["player"].id) == player), None)
    if focus is None and not player:
        focus = next((b for b in boards if viewer and b["player"].id == viewer.id), None)
    index = next(i for i, w in enumerate(ctx.weeks) if w.id == shown.id)
    return render(request, "days.html", {
        "shell": base, "week": shown, "number": ctx.number(shown),
        "is_current": shown.id == ctx.current.id, "is_open": shown.id in open_ids,
        "earlier": ctx.weeks[index - 1] if index > 0 else None,
        "later": ctx.weeks[index + 1] if index + 1 < len(ctx.weeks) else None,
        "boards": boards, "focus": focus, "saved_day": picked_day(saved), "note_saved": note == "1",
        "corrected": picked_day(corrected), "problem": edits.EQUITY_PROBLEMS.get(problem, ""), "changes": len(changes.of_week(db, focus["player"].id, shown.id)) if focus else 0,
        "may_act": bool(focus and viewer and viewer.may_act_for(focus["player"].id)),
        "zone": services.app_tz(), "today": services.today(), "note": take_admin_note(request) if viewer and viewer.is_admin else {},
        "title": "Days",
    })


def _day_target(request: Request, db: Session, player_id: str, day: str) -> tuple[Player, Week, date]:
    """The player and day a day action is for, checked: theirs (or the admin's), in an open week, not ahead."""
    base = shell(db)
    if base is None:
        raise HTTPException(404, "The battle is not set up yet.")
    ctx = base["ctx"]
    person = upload_target(request, ctx, player_id)
    if person is None:
        raise HTTPException(403, "You can only change your own days.")
    may_send(request, ctx, person.id)
    trading_day = picked_day(day)
    if trading_day is None or trading_day > services.today():
        raise HTTPException(409, "Choose today or an earlier day.")
    week = services.week_of_day(ctx, trading_day)
    if week is None or week not in services.submittable_weeks(ctx, person) and not (viewer_of(request).is_admin and ctx.plays(person.id, week)):
        raise HTTPException(409, "That day's week is closed, so its days stay as they are.")
    return person, week, trading_day


@app.post("/days/no-trades")
def day_no_trades(
    request: Request, player_id: str = Form(""), day: str = Form(""), notes: str = Form(""),
    db: Session = Depends(get_db),
):
    """Mark a day as having no trades: it then counts as sent, with nothing to read or score."""
    person, week, trading_day = _day_target(request, db, player_id, day)
    try:
        services.mark_no_trades(db, person, week, trading_day, notes.strip()[:500])
    except services.SubmissionError as exc:
        db.rollback()
        base = shell(db)
        return submit_form(request, base, db, errors=exc.messages,
                           values={"player_id": player_id, "day": day, "notes": notes}, status_code=400)
    return RedirectResponse(f"/days?week={week.week_start}&player={person.id}&saved={trading_day}", status_code=303)


@app.post("/days/no-trades/clear")
def day_no_trades_clear(request: Request, player_id: str = Form(""), day: str = Form(""), db: Session = Depends(get_db)):
    person, week, trading_day = _day_target(request, db, player_id, day)
    services.clear_no_trades(db, person, week, trading_day)
    return RedirectResponse(f"/days?week={week.week_start}&player={person.id}", status_code=303)


@app.post("/admin/days/remove")
def day_remove(request: Request, tasks: BackgroundTasks, player_id: str = Form(""), day: str = Form(""), db: Session = Depends(get_db)):
    """The admin takes a saved day out again: its orders go to the list of changes, its pictures to the library."""
    viewer = require_admin(request)
    person, week, trading_day = _day_target(request, db, player_id, day)
    here = f"/days?week={week.week_start}&player={person.id}"
    try:
        count = services.clear_day(db, person, week, trading_day, db.get(Player, viewer.id))
    except services.SubmissionError as exc:
        db.rollback()
        return admin_note(request, to=f"{here}#d-{trading_day}", error=" ".join(exc.messages))
    activity.record("admin-day-remove", request, by=viewer.name, player=person.id, name=person.name, day=str(trading_day), orders=count)
    tasks.add_task(challenge_pages.study_work(db, person.id))
    return admin_note(request, to=f"{here}#d-{trading_day}", done=f"{present.long_day(trading_day)} is taken out, with {present.plural(count, 'order')}.")


@app.get("/days/no-trades")
@app.get("/days/no-trades/clear")
def day_actions_get():
    return RedirectResponse("/days", status_code=303)


# ---------------------------------------------------------------------------
# Status: is everything the app depends on wired up?
# ---------------------------------------------------------------------------

_status_cache: dict = {"at": 0.0, "checks": None}
STATUS_CACHE_SECONDS = 60  # the checks write to the bucket and call Google; do not repeat them on every reload


def status_checks() -> list[doctor.Check]:
    now = time.monotonic()
    if _status_cache["checks"] is None or now - _status_cache["at"] > STATUS_CACHE_SECONDS:
        _status_cache["checks"] = doctor.run_checks(contact=True)
        _status_cache["at"] = now
    return _status_cache["checks"]


_model_test: dict = {"at": 0.0, "check": None}
MODEL_TEST_SHOWN_SECONDS = 15 * 60  # how long the last read-test result stays on the Status page


def last_model_test() -> Optional[dict]:
    check = _model_test["check"]
    if check is None:
        return None
    age = time.monotonic() - _model_test["at"]
    if age > MODEL_TEST_SHOWN_SECONDS:
        return None
    minutes = int(age // 60)
    return {"check": check, "when": "just now" if minutes < 1 else present.plural(minutes, "minute") + " ago"}


def status_response(request: Request, db: Session):
    checks = list(status_checks())
    try:  # this page must render even when the database is the thing that is broken
        base = shell(db)
        usage = [(name, cap - left, cap) for name, left, cap in services.shared_budget(db, get_settings(), shared_providers())]
    except Exception:
        db.rollback()
        base, usage = None, None
    settings = get_settings()
    return render(request, "status.html", {
        "shell": base, "checks": checks, "usage": usage,
        "all_ok": all(check.status == doctor.OK for check in checks),
        "any_failed": any(check.status == doctor.FAIL for check in checks),
        "gemini_ready": bool(settings.gemini_api_key and settings.gemini_model),
        "model_test": last_model_test(),
        "title": "Status",
    })


@app.get("/status", response_class=HTMLResponse)
def status_page(request: Request, db: Session = Depends(get_db)):
    if viewer_of(request) is not None:  # nobody is signed in only while the database is down
        require_admin(request)
    return status_response(request, db)


@app.post("/status/model-test")
def status_model_test(
    request: Request, db: Session = Depends(get_db), gemini: Optional[GeminiClient] = Depends(get_gemini),
):
    require_admin(request)
    """One real read of a built-in test image. Costs one model call, so it is a button, never automatic.

    The result is kept for a while and the browser is sent back to /status, so
    reloading the page shows the result again instead of spending another call.
    """
    name = "Model read test"
    if gemini is None or not gemini.ready:
        result = doctor.Check(name, doctor.FAIL, "The Gemini key or model name is not set.", "See DEPLOY.md step 3.")
    else:
        try:
            if services.calls_remaining(db) < 1:
                result = doctor.Check(name, doctor.WARN, "Today's model budget is used up.", f"Try again after {services.quota_reset()}.")
            else:
                services.record_call(db)
                result = doctor.model_test(gemini)
        except DBAPIError:
            db.rollback()
            result = doctor.Check(name, doctor.FAIL, "The database did not answer, so the call could not be counted.")
    _model_test.update(at=time.monotonic(), check=result)
    return RedirectResponse("/status#model-test", status_code=303)


# ---------------------------------------------------------------------------
# Admin: players, passcodes, backup and reset
# ---------------------------------------------------------------------------

# What the last admin action wants to say, shown once by the next GET /admin. A new
# passcode travels only here, in memory, never in an address. Keyed by the admin's
# sign-in, so another device never sees it. One server process, so memory is enough.
_admin_notes: dict[str, tuple[float, dict]] = {}
ADMIN_NOTE_SECONDS = 10 * 60


def take_admin_note(request: Request) -> dict:
    """What the last action wants to say, once."""
    stamp, note = _admin_notes.pop(sign_in_key(request), (0.0, {}))
    return note if time.monotonic() - stamp <= ADMIN_NOTE_SECONDS else {}


def admin_note(request: Request, to: str = "/admin/players", **note) -> RedirectResponse:
    now = time.monotonic()
    for key in [k for k, (at, _) in _admin_notes.items() if now - at > ADMIN_NOTE_SECONDS]:
        _admin_notes.pop(key, None)
    _admin_notes[sign_in_key(request)] = (now, note)
    return RedirectResponse(to, status_code=303)


def admin_player(db: Session, ctx: Optional[services.Context], player_id: int) -> Player:
    player = next((p for p in ctx.players if p.id == player_id), None) if ctx else None
    if player is None:
        raise HTTPException(404, "That player is not in this battle.")
    return player


@app.get("/admin/players", response_class=HTMLResponse)
def admin_page(request: Request, db: Session = Depends(get_db)):
    require_admin(request)
    base = shell(db)
    if base is None:
        return not_seeded(request)
    note = take_admin_note(request)
    ctx = base["ctx"]
    return render(request, "admin_players.html", {
        "shell": base, "rows": admin.roster(db, ctx), "note": note,
        "own_keys": admin.own_keys(db),
        "inbox": feedback.inbox(db), "kinds": feedback.KINDS, "unhandled": feedback.unhandled(db),
        "can_email": feedback.can_email(get_settings()),
        "week_number": ctx.number(ctx.current),
        "submissions": sum(1 for _ in base["data"].confirmed) + len(base["data"].drafts),
        "reset_word": admin.RESET_WORD, "name_max": admin.NAME_MAX,
        "install_url": str(request.base_url) + "install",
        "title": "Players",
    })


@app.post("/admin/players")
def admin_add(request: Request, name: str = Form(""), db: Session = Depends(get_db)):
    viewer = require_admin(request)
    ctx = services.load_context(db)
    if ctx is None:
        return not_seeded(request)
    try:
        player, code = admin.add_player(db, ctx, name)
    except admin.AdminError as exc:
        return admin_note(request, error=str(exc), name=name)
    activity.record("admin-add-player", request, by=viewer.name, player=player.id, name=player.name)
    return admin_note(request, done=f"{player.name} is in the battle from this week.",
                      passcode=code, passcode_for=player.name)


@app.post("/admin/players/{player_id}/rename")
def admin_rename(request: Request, player_id: int, name: str = Form(""), db: Session = Depends(get_db)):
    viewer = require_admin(request)
    ctx = services.load_context(db)
    player = admin_player(db, ctx, player_id)
    try:
        old = admin.rename_player(db, ctx, player, name)
    except admin.AdminError as exc:
        return admin_note(request, error=str(exc))
    if old != player.name:
        activity.record("admin-rename", request, by=viewer.name, player=player.id, old=old, name=player.name)
    return admin_note(request, done=f"{old} is now called {player.name}." if old != player.name else "Nothing changed.")


@app.post("/admin/players/{player_id}/passcode")
def admin_passcode(request: Request, player_id: int, db: Session = Depends(get_db)):
    viewer = require_admin(request)
    ctx = services.load_context(db)
    player = admin_player(db, ctx, player_id)
    if player.id == viewer.id:
        return admin_note(request, error="Your own passcode is ADMIN_PASSCODE on the server. Change it there and restart.")
    code = admin.new_passcode(db, player)
    activity.record("admin-new-passcode", request, by=viewer.name, player=player.id, name=player.name)
    return admin_note(request, done=f"{player.name} has a new passcode. The old one no longer works, "
                                    f"and their devices are signed out.", passcode=code, passcode_for=player.name)


@app.post("/admin/players/{player_id}/remove")
def admin_remove(request: Request, player_id: int, db: Session = Depends(get_db)):
    viewer = require_admin(request)
    ctx = services.load_context(db)
    player = admin_player(db, ctx, player_id)
    try:
        out_from = admin.remove_player(db, ctx, player)
    except admin.AdminError as exc:
        return admin_note(request, error=str(exc))
    activity.record("admin-remove-player", request, by=viewer.name, player=player.id, name=player.name,
                    from_week=out_from)
    return admin_note(request, done=f"{player.name} is out of the battle from week {out_from}. "
                                    "Their past weeks stay in the history.")


@app.post("/admin/players/{player_id}/view-only")
def admin_view_only(request: Request, player_id: int, db: Session = Depends(get_db)):
    viewer = require_admin(request)
    ctx = services.load_context(db)
    player = admin_player(db, ctx, player_id)
    try:
        out_from = admin.make_view_only(db, ctx, player)
    except admin.AdminError as exc:
        return admin_note(request, error=str(exc))
    activity.record("admin-view-only", request, by=viewer.name, player=player.id, name=player.name,
                    from_week=out_from)
    return admin_note(request, done=f"{player.name} is view only: out of the battle from week {out_from}, and "
                                    "can still sign in to see every page, but not upload.")


@app.post("/admin/players/{player_id}/stop-viewing")
def admin_stop_viewing(request: Request, player_id: int, db: Session = Depends(get_db)):
    viewer = require_admin(request)
    ctx = services.load_context(db)
    player = admin_player(db, ctx, player_id)
    try:
        admin.stop_viewing(db, player)
    except admin.AdminError as exc:
        return admin_note(request, error=str(exc))
    activity.record("admin-stop-viewing", request, by=viewer.name, player=player.id, name=player.name)
    return admin_note(request, done=f"{player.name} can no longer sign in and is signed out. "
                                    "Their past weeks stay in the history.")


@app.post("/admin/players/{player_id}/delete")
def admin_delete(request: Request, player_id: int, confirm: str = Form(""), db: Session = Depends(get_db)):
    viewer = require_admin(request)
    if jobs.busy():
        return admin_note(request, error="Nothing was deleted: pictures are being read or a review is being "
                                         "written. Try again in a minute.")
    ctx = services.load_context(db)
    player = admin_player(db, ctx, player_id)
    try:
        storage: Optional[Storage] = get_storage()
    except ConfigError:
        storage = None
    try:
        result = admin.delete_player(db, ctx, player, confirm, storage)
    except admin.AdminError as exc:
        return admin_note(request, error=str(exc))
    activity.record("admin-delete-player", request, by=viewer.name, player=player_id, name=result.name,
                    uploads=result.uploads)
    _status_cache["checks"] = None  # the Status page lists the players
    done = (f"{result.name} is deleted for good, with {present.plural(result.uploads, 'upload')}. "
            "Everything of theirs is gone from the battle.")
    if result.files_left:
        done += f" {present.plural(result.files_left, 'picture file')} could not be deleted from storage."
    return admin_note(request, done=done)


@app.get("/admin/backup")
def admin_backup(request: Request, db: Session = Depends(get_db)):
    viewer = require_admin(request)
    activity.record("admin-backup", request, by=viewer.name)
    stamp = utcnow().strftime("%Y-%m-%d-%H%M")
    return Response(admin.backup(db), media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="tradebattle-backup-{stamp}.json"',
        "Cache-Control": "no-store",
    })


RESET_AT = "/admin?open=clear#clear"  # where the form is (templates/admin.html)


@app.post("/admin/reset")
def admin_reset(request: Request, confirm: str = Form(""), db: Session = Depends(get_db)):
    viewer = require_admin(request)
    if confirm.strip() != admin.RESET_WORD:
        return admin_note(request, to=RESET_AT, error=f"Nothing was cleared: type {admin.RESET_WORD} in capitals to confirm.")
    if jobs.busy():
        return admin_note(request, to=RESET_AT, error="Nothing was cleared: pictures are being read or a review is being "
                                                      "written. Try again in a minute.")
    ctx = services.load_context(db)
    if ctx is None:
        return not_seeded(request)
    try:
        storage: Optional[Storage] = get_storage()
    except ConfigError:
        storage = None
    result = admin.reset_season(db, ctx, storage)
    activity.record("admin-reset-season", request, by=viewer.name, weeks=result.weeks, uploads=result.submissions)
    jobs.forget_problems()
    done = (f"Cleared {present.plural(result.weeks, 'week')} and {present.plural(result.submissions, 'upload')}. "
            "The season starts again this week, as week 1.")
    if result.files_left:
        done += f" {present.plural(result.files_left, 'picture file')} could not be deleted from storage."
    return admin_note(request, to=RESET_AT, done=done)


# Form targets that a bookmark or a typed address may open with GET: go to the page instead.
@app.get("/admin/players/{player_id}/rename")
@app.get("/admin/players/{player_id}/passcode")
@app.get("/admin/players/{player_id}/remove")
@app.get("/admin/players/{player_id}/view-only")
@app.get("/admin/players/{player_id}/stop-viewing")
@app.get("/admin/players/{player_id}/delete")
@app.get("/admin/reset")
@app.get("/admin/days/remove")
def admin_form_get():
    return RedirectResponse("/admin/players", status_code=303)


@app.get("/status/model-test")
def status_model_test_get():
    return RedirectResponse("/status", status_code=303)


@app.get("/week/{week_start}/review")
def review_get(week_start: str):
    return RedirectResponse(f"/week/{week_start}#review", status_code=303)


@app.get("/week/{week_start}/breakdown/insight")
def insight_week_get(week_start: str):
    return RedirectResponse(f"/week/{week_start}/breakdown#insight", status_code=303)


@app.get("/week/{week_start}/breakdown/season/insight")
def insight_season_get(week_start: str):
    return RedirectResponse(f"/week/{week_start}/breakdown/season#insight", status_code=303)


@app.get("/submit/{submission_id}/read")
@app.get("/submit/{submission_id}/discard")
def read_again_get(submission_id: int):
    return RedirectResponse(f"/submit/{submission_id}/confirm", status_code=303)


# ---------------------------------------------------------------------------
# PWA plumbing and errors
# ---------------------------------------------------------------------------

@app.get("/manifest.json")
def manifest():
    return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    # Served from the root so its scope covers the whole app.
    body = (STATIC_DIR / "sw.js").read_text(encoding="utf-8").replace("__ASSET_VERSION__", ASSET_VERSION)
    return Response(body, media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
def favicon():
    return FileResponse(STATIC_DIR / "icons" / "favicon.ico", media_type="image/x-icon")


@app.get("/apple-touch-icon.png")
def apple_touch_icon(request: Request):
    """An iPhone asks here when it adds the app to the Home Screen: the icon chosen in Appearance."""
    return FileResponse(STATIC_DIR / "icons" / icon_file(appearance_of(request)["icon"]), media_type="image/png")


@app.exception_handler(SignInRequired)
def sign_in_required(request: Request, exc: SignInRequired):
    """Not signed in: to the sign-in page, then back here. A stale cookie is dropped on the way."""
    target = request.url.path if request.method == "GET" else "/"
    if request.method == "GET" and request.url.query:
        target += "?" + request.url.query
    response = RedirectResponse("/login" + ("" if target == "/" else "?" + urlencode({"next": target})),
                                status_code=303)
    if request.cookies.get(auth.COOKIE):
        response.delete_cookie(auth.COOKIE, path="/")
    return response


@app.exception_handler(AppClosed)
def app_closed(request: Request, exc: AppClosed):
    return render(request, "closed.html", {  # in Player mode the admin is shut out too, with a button back
        "shell": None, "me": None, "title": "Back soon", "message": str(exc) or "The admin is working on the app. Everything you saved is safe.",
    }, status_code=503)


@app.exception_handler(DBAPIError)
def database_unavailable(request: Request, exc: DBAPIError):
    """The database did not answer: say so plainly instead of a bare 500."""
    return render(request, "error.html", {
        "shell": None, "title": "Database unavailable", "show_status": True,
        "message": "The database did not answer. A free database goes to sleep when idle and can take a few "
                   "seconds to wake, so try again. If it keeps happening, the Status page says what is wrong.",
        "retry": request.method == "GET",
    }, status_code=503)


@app.exception_handler(DataError)
def impossible_value(request: Request, exc: DataError):
    """The database answered, but no row can have such a value (an id of thirty digits in the address)."""
    activity.record("value-refused", request, page=request.url.path[:200])
    found = request.method == "GET"
    return render(request, "error.html", {
        "shell": None, "title": "Not found" if found else "Not sent",
        "message": "There is no page at this address." if found else "One of the values is too large to save. Go back and check it.",
    }, status_code=404 if found else 400)


@app.exception_handler(ConfigError)
def not_configured(request: Request, exc: ConfigError):
    return render(request, "error.html", {
        "shell": None, "title": "Setup is not finished", "show_status": True,
        "message": f"The server is missing a setting: {exc}",
    }, status_code=503)


@app.exception_handler(RequestValidationError)
def malformed_request(request: Request, exc: RequestValidationError):
    """A mistyped address (/submit/abc/confirm) or a form that arrived cut short:
    a page that says so, never FastAPI's JSON."""
    if any(error.get("loc", ("",))[0] == "path" for error in exc.errors()):
        return render(request, "error.html", {
            "shell": None, "title": "Not found", "message": "There is no page at this address.",
        }, status_code=404)
    return render(request, "error.html", {
        "shell": None, "title": "Not sent",
        "message": "The form did not arrive complete. Go back, check it and send it again.",
    }, status_code=400)


@app.exception_handler(StarletteHTTPException)
def http_error(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 405:
        return render(request, "error.html", {
            "shell": None, "title": "Not available",
            "message": "This address only takes form submissions. Use the buttons on the page instead.",
        }, status_code=405)
    if exc.status_code == 400:  # Starlette could not read the form (an upload cut off on a bad connection)
        return render(request, "error.html", {
            "shell": None, "title": "Not sent",
            "message": "The form did not arrive complete, often because the connection dropped during the "
                       "upload. Go back, check it and send it again.",
        }, status_code=400)
    if exc.status_code == 409:  # understood, but the battle's own rules say no: a closed week, a day to come
        return render(request, "error.html", {
            "shell": None, "title": "Not possible", "message": str(exc.detail),
        }, status_code=409)
    if exc.status_code == 403:
        return render(request, "error.html", {
            "shell": None, "title": "Not yours to open", "message": str(exc.detail),
        }, status_code=403)
    if exc.status_code != 404:
        return render(request, "error.html", {
            "shell": None, "title": "Something went wrong",
            "message": f"The server could not answer this request (HTTP {exc.status_code}).", "show_status": True,
        }, status_code=exc.status_code)
    message = str(exc.detail)
    if message == "Not Found":  # Starlette's default: no route matched
        message = "There is no page at this address."
    return render(request, "error.html", {"shell": None, "title": "Not found", "message": message}, status_code=404)


# The Challenge pages use the helpers above, so they come in once everything here exists.
from . import challenge_pages, control_pages, control_room, desk_pages, film_pages, market_pages, picture_pages  # noqa: E402

app.include_router(challenge_pages.router)
app.include_router(control_pages.router)
app.include_router(control_room.router)
app.include_router(market_pages.router)
app.include_router(picture_pages.router)
app.include_router(desk_pages.router)
app.include_router(film_pages.router)
