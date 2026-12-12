"""End-to-end run on sample captures: upload -> read -> confirm -> trades in the database.

Drives the real application over HTTP (in-process), against the database in
DATABASE_URL and the configured capture storage. Everything is real except,
by default, the model: with no --live flag the Gemini HTTP transport is
replaced by one that replays recorded readings for the sample captures, so
the run costs nothing and needs no key. The replayed second reading of the
first screenshot is deliberately uncertain (one disagreement, one low
confidence), so the confirmation gate is exercised too.

    python scripts/e2e_sample.py                      full run; exits 1 if a result is wrong
    python scripts/e2e_sample.py --stop-after-upload  leave a draft to look at
    python scripts/e2e_sample.py --live               call the real Gemini API

It writes a sample week for both seeded players, so it refuses to run against
anything but a local database unless --force is given.
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import warnings
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.filterwarnings("ignore")

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app import auth, jobs, quality, services  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import new_session  # noqa: E402
from app.gemini import GeminiClient  # noqa: E402
from app.groq import GroqClient  # noqa: E402
from app.main import app, get_gemini  # noqa: E402
from app.models import ApiUsage, Player, Submission, Trade, UnfilledOrder  # noqa: E402
from tests import sample  # noqa: E402

REPLAY_MODEL = "fixture-replay (no model was called)"
REPLAY_REVIEW = (
    "This text is a fixture returned by the replay transport in scripts/e2e_sample.py. "
    "No model was called, so it says nothing about the week."
)
problems: list[str] = []


REPLAY_FEEDBACK = {
    "reply": "Fixture reply from the replay transport: thank you.",
    "understanding": "Fixture understanding.",
    "thinking": "Fixture thinking from the replay transport: no model was called.",
    "area": "Fixture area",
    "priority": "medium",
}


def replay_text(prompt: str) -> str:
    """A schema-bound text answer: the feedback read, or the deep breakdown."""
    if "You read feedback that a player" in prompt:
        return json.dumps(REPLAY_FEEDBACK)
    return replay_insight(prompt)


def replay_insight(prompt: str) -> str:
    """A deep-breakdown answer shaped by the figures in the prompt, so every name and
    trip id in it exists. It is a fixture: it says nothing about the trades."""
    marker = "JSON:\n"
    payload = json.loads(prompt[prompt.rindex(marker) + len(marker):])
    players = []
    for player in payload["players"]:
        trips = player["trips"]
        players.append({
            "name": player["name"],
            "strategy": "Fixture text from the replay transport: no model was called.",
            "verdict": "not enough data" if player["summary"]["closed_trips"] < 3 else "mixed",
            "verdict_reason": "Fixture text.",
            "strengths": ["Fixture strength."] if trips else [],
            "risks": ["Fixture risk."],
            "trades": [{"id": t["id"], "grade": ("good", "fair", "poor")[i % 3], "note": "Fixture note."}
                       for i, t in enumerate(trips[:3])] + [{"id": "T99", "grade": "good", "note": "dropped"}],
            "focus": "Fixture focus.",
        })
    players.append({"name": "Nobody", "strategy": "", "verdict": "mixed", "verdict_reason": "", "strengths": [],
                    "risks": [], "trades": [], "focus": ""})  # an invented player is dropped too
    return json.dumps({"comparison": "Fixture comparison from the replay transport.", "players": players})


def expect(condition: bool, what: str) -> None:
    if not condition:
        problems.append(what)
        print(f"  !! expected: {what}")


def png(image) -> bytes:
    return quality.to_png(image)


def build_samples(monday):
    """(filename, image, pass-1 reading, pass-2 reading) for each player's captures."""
    orders = sample.DAVID_ORDERS
    first, second = orders[:5], orders[3:]
    columns = sample.BRACKET_HEADERS  # this player's captures show Take Profit and Stop Loss
    reading_1 = sample.history_reading(first, monday, cut_off_bottom=True, headers=columns)
    unsure = json.loads(json.dumps(reading_1))
    unsure["rows"][2]["fill_price"] = "415.26"  # MSFT sell: the first reading says 415.25
    unsure["rows"][0]["confidence"]["qty"] = 0.62  # AAPL sell: same digits, low confidence
    reading_2 = sample.history_reading(second, monday, cut_off_top=True, headers=columns)
    david_account = sample.account_reading(sample.DAVID_END_EQUITY, sample.DAVID_END_EQUITY)
    rival_history = sample.history_reading(sample.RIVAL_ORDERS, monday)
    rival_account = sample.account_reading(sample.RIVAL_END_EQUITY, sample.RIVAL_END_EQUITY)
    david = [
        ("history_1.png", sample.render_history(first, monday, columns), reading_1, unsure),
        ("history_2.png", sample.render_history(second, monday, columns), reading_2, reading_2),
        ("account_summary.png", sample.render_account(sample.DAVID_END_EQUITY, sample.DAVID_END_EQUITY, "247.00"),
         david_account, david_account),
    ]
    rival = [
        ("history.png", sample.render_history(sample.RIVAL_ORDERS, monday), rival_history, rival_history),
        ("account_summary.png", sample.render_account(sample.RIVAL_END_EQUITY, sample.RIVAL_END_EQUITY, "-290.00"),
         rival_account, rival_account),
    ]
    return david, rival


def replay_client(samples) -> GeminiClient:
    """A Gemini client whose transport answers from recorded readings, keyed by the image sent."""
    readings = {}
    for _, image, first, second in samples:
        readings[services.sha256_hex(png(image))] = first
        readings[services.sha256_hex(quality.second_pass_png(image))] = second

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        parts = body["contents"][0]["parts"]
        if "inline_data" in parts[0]:
            sent = base64.b64decode(parts[0]["inline_data"]["data"])
            text = json.dumps(readings[services.sha256_hex(sent)])
        elif body["generationConfig"].get("responseSchema"):
            text = replay_text(parts[0]["text"])
        else:
            text = REPLAY_REVIEW
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})

    return GeminiClient("replay", REPLAY_MODEL, http=httpx.Client(transport=httpx.MockTransport(handler)))


REPLAY_GROQ_MODEL = "fixture-replay-groq (no model was called)"


def replay_groq_client(samples, model: str = REPLAY_GROQ_MODEL) -> GroqClient:
    """A Groq client whose transport answers from the same recorded readings, keyed by the image sent."""
    readings = {}
    for _, image, first, second in samples:
        readings[services.sha256_hex(png(image))] = first
        readings[services.sha256_hex(quality.second_pass_png(image))] = second

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        content = body["messages"][0]["content"]
        if isinstance(content, str):  # a text call: the feedback read
            text = replay_text(content)
        else:
            sent = base64.b64decode(content[1]["image_url"]["url"].split(",", 1)[1])
            text = json.dumps(readings[services.sha256_hex(sent)])
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": text}}]})

    return GroqClient("replay", model, http=httpx.Client(transport=httpx.MockTransport(handler)))


def truth_for(orders, monday) -> dict:
    """Correct cell text per order id, used to resolve cells the readings disagreed on."""
    table = {}
    for order in orders:
        table[order.order_id] = {
            "symbol": order.symbol, "side": order.side, "order_type": order.order_type, "qty": order.qty,
            "fill_price": order.fill_price or "", "commission": order.commission or "",
            "take_profit": order.take_profit or "", "stop_loss": order.stop_loss or "",
            "closing_time": order.closing_time(monday), "order_id": order.order_id, "status": order.status,
        }
    return table


def calls_counted() -> int:
    with new_session() as db:
        return db.scalar(select(func.coalesce(func.sum(ApiUsage.calls), 0))) or 0


def signed_in_client(player_id: int, device: str = "scripts/e2e_sample.py") -> TestClient:
    """A browser signed in as this player. The sign-in is made directly, so no passcode is needed."""
    with new_session() as db:
        token = auth.sign_in(db, db.get(Player, player_id), device=device)
    client = TestClient(app, follow_redirects=False)
    client.cookies.set(auth.COOKIE, token)
    return client


def upload(client, player, week_start, samples, end_equity) -> int:
    """Upload a player's captures and wait until the background reading has finished."""
    files = [("files", (name, png(image), "image/png")) for name, image, _, _ in samples]
    response = client.post("/submit", files=files, data={
        "player_id": str(player.id), "week_start": str(week_start), "end_equity": end_equity,
        "notes": "sample week from scripts/e2e_sample.py",
    })
    if response.status_code != 303:
        raise SystemExit(f"upload for {player.name} failed: HTTP {response.status_code}\n{response.text[:1500]}")
    submission_id = int(response.headers["location"].split("/")[2])
    wait_for_reading(client, submission_id)
    return submission_id


def wait_for_reading(client, submission_id: int, timeout: float = 600.0) -> None:
    deadline = time.monotonic() + timeout
    while True:
        page = client.get(f"/submit/{submission_id}/confirm")
        if 'data-reading="running"' not in page.text:
            break
        if time.monotonic() > deadline:
            raise SystemExit("the captures were still being read after 10 minutes")
        time.sleep(0.25)
    if "data-reading=" in page.text:
        with new_session() as db:
            progress = services.reading_progress(db.get(Submission, submission_id), job_alive=False)
        raise SystemExit(f"reading did not finish ({progress.done} of {progress.total}): {progress.error}")


def confirmation_form(submission_id: int, truth: dict) -> tuple[dict, dict, int]:
    """(form as the page presents it, form with every flagged cell resolved, flagged count)."""
    with new_session() as db:
        submission = db.get(Submission, submission_id)
        draft = services.build_draft(submission, submission.week)
        view = services.build_confirm_view(draft, submission)
    untouched = {cell.name: cell.value for row in view.rows for cell in row.cells}
    untouched["end_equity"] = view.equity.value
    resolved = dict(untouched)
    for row in view.rows:
        order_id = next((c.value for c in row.cells if c.field == "order_id"), "")
        for cell in row.cells:
            if cell.flagged:
                if not cell.value:
                    resolved[cell.name] = truth.get(order_id, {}).get(cell.field) or (cell.candidates or [""])[0]
                resolved[cell.name + ".ok"] = "1"
    if view.equity.flagged:
        resolved["end_equity.ok"] = "1"
    return untouched, resolved, view.flagged_total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--live", action="store_true", help="call the real Gemini API (needs GEMINI_API_KEY)")
    parser.add_argument("--stop-after-upload", action="store_true", help="upload player 1 only and leave the draft")
    parser.add_argument("--force", action="store_true", help="allow a non-local database")
    args = parser.parse_args()

    settings = get_settings()
    host = urlsplit(settings.database_url).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1") and not args.force:
        raise SystemExit(f"DATABASE_URL points at '{host}', not a local database. Refusing without --force.")

    with new_session() as db:
        ctx = services.load_context(db)
        if ctx is None or len(ctx.players) < 2:
            raise SystemExit("Run the migrations and the seed script first (with --player2 for a second player).")
        first_player, second_player = ctx.players[0], ctx.players[1]
        monday = ctx.current.week_start
    david_samples, rival_samples = build_samples(monday)
    replay = not args.live
    # The breakdown opens at Friday's market close: run as if this week's trading were over.
    friday_close = services.breakdown_opens(ctx.current)
    services.now = lambda: max(friday_close + timedelta(hours=1), datetime.now(timezone.utc))

    if args.live:
        if not (settings.gemini_api_key and settings.gemini_model):
            raise SystemExit("--live needs GEMINI_API_KEY and GEMINI_MODEL.")
        print(f"model: {settings.gemini_model} (live)")
    else:
        app.dependency_overrides[get_gemini] = lambda: replay_client(david_samples + rival_samples)
        print("model: recorded readings replayed; the Gemini API is NOT called")
    client = signed_in_client(first_player.id)  # the first player runs the battle (the admin)
    rival = signed_in_client(second_player.id)
    print(f"week: {monday} .. {ctx.current.week_end}")

    # --- player 1: three captures, two of them overlapping scroll screenshots
    before = calls_counted()
    david_id = upload(client, first_player, monday, david_samples, sample.DAVID_END_EQUITY)
    print(f"{first_player.name}: uploaded 3 captures -> submission {david_id}, model calls used: {calls_counted() - before}")
    page = client.get(f"/submit/{david_id}/confirm")
    untouched, resolved, flagged = confirmation_form(david_id, truth_for(sample.DAVID_ORDERS, monday))
    print(f"{first_player.name}: GET confirm page -> {page.status_code}; cells flagged for review: {flagged}")
    expect(page.status_code == 200, "confirm page returns 200")
    if replay:
        expect(flagged == 2, "exactly the two uncertain cells are flagged")
    if args.stop_after_upload:
        print(f"stopped after upload; draft is at /submit/{david_id}/confirm")
        sys.exit(1 if problems else 0)
    if flagged:
        refused = client.post(f"/submit/{david_id}/confirm", data=untouched)
        with new_session() as db:
            rows = db.scalar(select(func.count()).select_from(Trade).where(Trade.submission_id == david_id))
        print(f"{first_player.name}: POST without confirming flagged cells -> {refused.status_code}; trades written: {rows}")
        expect(refused.status_code == 400 and rows == 0, "an unconfirmed flagged cell is refused and writes no trades")
    saved = client.post(f"/submit/{david_id}/confirm", data=resolved)
    print(f"{first_player.name}: POST with flagged cells resolved -> {saved.status_code} {saved.headers.get('location', '')}")
    expect(saved.status_code == 303, "confirming saves and redirects to the week")

    # --- same files again: served from the SHA-256 cache, no model calls
    before = calls_counted()
    david_id = upload(client, first_player, monday, david_samples, sample.DAVID_END_EQUITY)
    _, resolved, _ = confirmation_form(david_id, truth_for(sample.DAVID_ORDERS, monday))
    again = client.post(f"/submit/{david_id}/confirm", data=resolved)
    cached_calls = calls_counted() - before
    print(f"{first_player.name}: resubmitted the same 3 files -> model calls used: {cached_calls}; "
          f"confirm -> {again.status_code}")
    expect(cached_calls == 0 and again.status_code == 303, "resubmitting identical files costs no model calls")

    # --- player 2
    before = calls_counted()
    rival_id = upload(rival, second_player, monday, rival_samples, sample.RIVAL_END_EQUITY)
    _, resolved, flagged = confirmation_form(rival_id, truth_for(sample.RIVAL_ORDERS, monday))
    saved = rival.post(f"/submit/{rival_id}/confirm", data=resolved)
    print(f"{second_player.name}: uploaded 2 captures, model calls used: {calls_counted() - before}, "
          f"flagged: {flagged}, confirm -> {saved.status_code}")
    expect(saved.status_code == 303, "the second player's week saves")

    review = client.post(f"/week/{monday}/review")
    with new_session() as db:
        week_id = services.load_context(db).current.id
    started = time.monotonic()
    while jobs.writing_since(("review", week_id)) is not None and time.monotonic() - started < 600:
        time.sleep(0.2)  # written in the background; a busy live model can take minutes
    with new_session() as db:
        written = services.latest_review(db, services.load_context(db).current)
    problem = jobs.last_problem(("review", week_id))
    print(f"review: POST -> {review.status_code} {review.headers.get('location', '')}, written in "
          f"{time.monotonic() - started:.1f}s{', problem: ' + problem if problem else ''}")
    expect(written is not None, "the weekly review is written in the background and stored")

    # --- the trade breakdown and its deep read
    before = calls_counted()
    deep = client.post(f"/week/{monday}/breakdown/insight")
    with new_session() as db:
        key = (services.load_context(db).current.id, "week")
    started = time.monotonic()
    while jobs.writing_since(key) is not None and time.monotonic() - started < 600:
        time.sleep(0.2)  # written in the background; a busy live model can take minutes
    print(f"deep breakdown: POST -> {deep.status_code} {deep.headers.get('location', '')}, written in "
          f"{time.monotonic() - started:.1f}s, model calls used: {calls_counted() - before}"
          f"{', problem: ' + jobs.last_problem(key) if jobs.last_problem(key) else ''}")
    expect(deep.status_code == 303 and deep.headers.get("location") == f"/week/{monday}/breakdown#insight",
           "the deep breakdown is written and the page shown")
    expect(calls_counted() - before == 1, "the deep breakdown costs exactly one model call")
    with new_session() as db:
        stored = services.latest_insight(db, services.load_context(db).current, "week")
        names = [p["name"] for p in (stored.data["players"] if stored else [])]
        print(f"deep breakdown stored for: {', '.join(names) or 'nobody'}")
        expect(stored is not None and names == [first_player.name, second_player.name],
               "the stored breakdown covers both players, in seed order")
        if replay and stored is not None:
            ids = [t["id"] for p in stored.data["players"] for t in p["trades"]]
            expect("T99" not in ids and "Nobody" not in names, "trip ids and players the model invented are dropped")

    # --- what is in the database now
    with new_session() as db:
        ctx = services.load_context(db)
        data = services.load_season(db, ctx)
        detail = services.week_detail(db, data, ctx.current)
        total = db.scalar(select(func.count()).select_from(Trade).where(Trade.week_id == ctx.current.id))
        print(f"trades table: {total} rows for this week")
        for pw in detail.players:
            sub = pw.submission
            if sub is None:
                expect(False, f"{pw.player.name} has a confirmed submission")
                continue
            human = sum(1 for tv in pw.trades if tv.trade.human_edited)
            print(
                f"  {pw.player.name}: {len(pw.trades)} trades, return {pw.ret.return_pct:+.4f}%, "
                f"reconciled={sub.reconciled}, gap={sub.reconcile_gap:.2f}, "
                f"closed P&L {pw.stats.closed_pnl:.2f}, hand-edited trades {human}, "
                f"duplicates merged {sub.checks['duplicates_merged']}, equity check: {sub.checks['equity']['status']}"
            )
            expect(sub.reconciled, f"{pw.player.name}'s week reconciles")
        winner = detail.winner.name if detail.winner else "none"
        margin = "n/a" if detail.margin is None else f"{detail.margin:.4f}"
        print(f"week decided={detail.decided}, winner={winner}, margin={margin} points")
        print(f"model calls counted today: {services.calls_used(db)} of {settings.gemini_daily_cap}")
        expect(total == 8, "8 trade rows (6 + 2) for the week")
        levels = {
            t.order_id: (t.stop_loss, t.take_profit)
            for t in db.scalars(select(Trade).where(Trade.week_id == ctx.current.id)) if t.stop_loss is not None
        }
        expect(levels == {"2001234533": (Decimal("226.00"), Decimal("234.00")),
                          "2001234549": (Decimal("352.00"), Decimal("341.20"))},
               "the stop loss and take profit printed on two opening orders are stored with them")
        unfilled = [o.symbol for o in db.scalars(select(UnfilledOrder).where(UnfilledOrder.week_id == ctx.current.id))]
        expect(unfilled == ["NVDA"], "the cancelled NVDA order is kept once as an unfilled order, after resubmitting too")
        view = services.week_breakdown(db, data, ctx.current)
        david = view.players[0].breakdown
        risks = [(t.symbol, t.risk_pct, t.r_multiple) for t in david.trips]
        print(f"planned risk, {first_player.name}: " + ", ".join(
            f"{s} {'no stop' if r is None else f'{r:.2f}% / {m:+.2f}R'}" for s, r, m in risks))
        expect([(s, None if r is None else round(r, 2), None if m is None else round(m, 2)) for s, r, m in risks]
               == [("MSFT", None, None), ("TSLA", Decimal("0.20"), Decimal("1.69")),
                   ("AAPL", Decimal("0.24"), Decimal("1.53"))],
               "planned risk and R come from the stop levels: TSLA 0.20% +1.69R, AAPL 0.24% +1.53R, MSFT none")
        expect(detail.decided and detail.winner is not None and detail.winner.id == first_player.id,
               "the week is decided and the first player wins it")
    for path in ("/", f"/week/{monday}", f"/week/{monday}/breakdown", f"/week/{monday}/breakdown/season",
                 "/history", "/submit", "/status"):
        response = client.get(path)
        print(f"GET {path} -> {response.status_code}")
        expect(response.status_code == 200, f"GET {path} returns 200")
        if path == f"/week/{monday}/breakdown":
            expect(all(text in response.text for text in ("Planned risk", "+1.53R", "no stop seen")),
                   "the breakdown page shows the planned risk, the R of each trip and the trip with no stop")

    if problems:
        print(f"\nFAILED: {len(problems)} expectation(s) not met")
        sys.exit(1)
    print("\nOK: every expectation met")


if __name__ == "__main__":
    main()
