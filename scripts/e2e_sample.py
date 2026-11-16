"""End-to-end run on sample captures: upload -> extract -> confirm -> trades in the database.

Drives the real application over HTTP (in-process), against the database in
DATABASE_URL and the configured capture storage. Everything is real except,
by default, the model: with no --live flag the Gemini HTTP transport is
replaced by one that replays recorded readings for the sample captures, so
the run costs nothing and needs no key. The replayed second reading of the
first screenshot is deliberately uncertain (one disagreement, one low
confidence), so the confirmation gate is exercised too.

    venv\\Scripts\\python.exe scripts\\e2e_sample.py                      full run
    venv\\Scripts\\python.exe scripts\\e2e_sample.py --stop-after-upload  leave a draft to look at
    venv\\Scripts\\python.exe scripts\\e2e_sample.py --live               call the real Gemini API

It writes a sample week for both seeded players, so it refuses to run against
anything but a local database unless --force is given.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import warnings
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.filterwarnings("ignore")

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app import quality, services  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import new_session  # noqa: E402
from app.gemini import GeminiClient  # noqa: E402
from app.main import app, get_gemini  # noqa: E402
from app.models import ApiUsage, Extraction, Submission, Trade  # noqa: E402
from tests import sample  # noqa: E402

REPLAY_MODEL = "fixture-replay (no model was called)"
REPLAY_REVIEW = (
    "This text is a fixture returned by the replay transport in scripts/e2e_sample.py. "
    "No model was called, so it says nothing about the week."
)


def png(image) -> bytes:
    return quality.to_png(image)


def build_samples(monday):
    """(filename, bytes, pass-1 reading, pass-2 reading) for each player's captures."""
    orders = sample.DAVID_ORDERS
    first, second = orders[:5], orders[3:]
    reading_1 = sample.history_reading(first, monday, cut_off_bottom=True)
    unsure = json.loads(json.dumps(reading_1))
    unsure["rows"][2]["fill_price"] = "415.26"  # MSFT sell: the first reading says 415.25
    unsure["rows"][0]["confidence"]["qty"] = 0.62  # AAPL sell: same digits, low confidence
    reading_2 = sample.history_reading(second, monday, cut_off_top=True)
    david_account = sample.account_reading(sample.DAVID_END_EQUITY, sample.DAVID_END_EQUITY)
    rival_history = sample.history_reading(sample.RIVAL_ORDERS, monday)
    rival_account = sample.account_reading(sample.RIVAL_END_EQUITY, sample.RIVAL_END_EQUITY)
    david = [
        ("history_1.png", sample.render_history(first, monday), reading_1, unsure),
        ("history_2.png", sample.render_history(second, monday), reading_2, reading_2),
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
        import base64
        body = json.loads(request.content)
        parts = body["contents"][0]["parts"]
        if "inline_data" in parts[0]:
            sent = base64.b64decode(parts[0]["inline_data"]["data"])
            text = json.dumps(readings[services.sha256_hex(sent)])
        else:
            text = REPLAY_REVIEW
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})

    return GeminiClient("replay", REPLAY_MODEL, http=httpx.Client(transport=httpx.MockTransport(handler)))


def truth_for(orders, monday) -> dict:
    """Correct cell text per order id, used to resolve cells the readings disagreed on."""
    table = {}
    for order in orders:
        table[order.order_id] = {
            "symbol": order.symbol, "side": order.side, "order_type": order.order_type, "qty": order.qty,
            "fill_price": order.fill_price or "", "commission": order.commission or "",
            "closing_time": order.closing_time(monday), "order_id": order.order_id, "status": order.status,
        }
    return table


def calls_today() -> int:
    with new_session() as db:
        return db.scalar(select(func.coalesce(func.sum(ApiUsage.calls), 0))) or 0


def upload(client, player, week_start, samples, end_equity) -> int:
    files = [("files", (name, png(image), "image/png")) for name, image, _, _ in samples]
    response = client.post("/submit", files=files, data={
        "player_id": str(player.id), "week_start": str(week_start), "end_equity": end_equity,
        "notes": "sample week from scripts/e2e_sample.py",
    })
    if response.status_code != 303:
        raise SystemExit(f"upload for {player.name} failed: HTTP {response.status_code}\n{response.text[:1500]}")
    return int(response.headers["location"].split("/")[2])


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
            raise SystemExit("Run the migrations and the seed script first.")
        first_player, second_player = ctx.players[0], ctx.players[1]
        monday = ctx.current.week_start
    david_samples, rival_samples = build_samples(monday)

    if args.live:
        if not settings.gemini_api_key:
            raise SystemExit("--live needs GEMINI_API_KEY.")
        print(f"model: {settings.gemini_model} (live)")
    else:
        app.dependency_overrides[get_gemini] = lambda: replay_client(david_samples + rival_samples)
        print("model: recorded readings replayed; the Gemini API is NOT called")
    client = TestClient(app, follow_redirects=False)
    print(f"week: {monday} .. {ctx.current.week_end}")

    # --- player 1: three captures, two of them overlapping scroll screenshots
    before = calls_today()
    david_id = upload(client, first_player, monday, david_samples, sample.DAVID_END_EQUITY)
    print(f"{first_player.name}: uploaded 3 captures -> submission {david_id}, model calls used: {calls_today() - before}")
    page = client.get(f"/submit/{david_id}/confirm")
    untouched, resolved, flagged = confirmation_form(david_id, truth_for(sample.DAVID_ORDERS, monday))
    print(f"{first_player.name}: GET confirm page -> {page.status_code}; cells flagged for review: {flagged}")
    if args.stop_after_upload:
        print(f"stopped after upload; draft is at /submit/{david_id}/confirm")
        return
    if flagged:
        refused = client.post(f"/submit/{david_id}/confirm", data=untouched)
        with new_session() as db:
            rows = db.scalar(select(func.count()).select_from(Trade).where(Trade.submission_id == david_id))
        print(f"{first_player.name}: POST without confirming flagged cells -> {refused.status_code}; trades written: {rows}")
    saved = client.post(f"/submit/{david_id}/confirm", data=resolved)
    print(f"{first_player.name}: POST with flagged cells resolved -> {saved.status_code} {saved.headers.get('location', '')}")

    # --- same files again: served from the SHA-256 cache, no model calls
    before = calls_today()
    with new_session() as db:
        extraction_rows = db.scalar(select(func.count()).select_from(Extraction))
    david_id = upload(client, first_player, monday, david_samples, sample.DAVID_END_EQUITY)
    _, resolved, _ = confirmation_form(david_id, truth_for(sample.DAVID_ORDERS, monday))
    again = client.post(f"/submit/{david_id}/confirm", data=resolved)
    print(f"{first_player.name}: resubmitted the same 3 files -> model calls used: {calls_today() - before}; "
          f"confirm -> {again.status_code}")

    # --- player 2
    before = calls_today()
    rival_id = upload(client, second_player, monday, rival_samples, sample.RIVAL_END_EQUITY)
    _, resolved, flagged = confirmation_form(rival_id, truth_for(sample.RIVAL_ORDERS, monday))
    saved = client.post(f"/submit/{rival_id}/confirm", data=resolved)
    print(f"{second_player.name}: uploaded 2 captures, model calls used: {calls_today() - before}, "
          f"flagged: {flagged}, confirm -> {saved.status_code}")

    review = client.post(f"/week/{monday}/review")
    print(f"review: POST -> {review.status_code} {review.headers.get('location', '')}")

    # --- what is in the database now
    with new_session() as db:
        ctx = services.load_context(db)
        data = services.load_season(db, ctx)
        detail = services.week_detail(db, data, ctx.current)
        total = db.scalar(select(func.count()).select_from(Trade))
        print(f"trades table: {total} rows in total")
        for pw in detail.players:
            sub = pw.submission
            human = sum(1 for tv in pw.trades if tv.trade.human_edited)
            print(
                f"  {pw.player.name}: {len(pw.trades)} trades, return {pw.ret.return_pct:+.4f}%, "
                f"reconciled={sub.reconciled}, gap={sub.reconcile_gap:.2f}, "
                f"closed P&L {pw.stats.closed_pnl:.2f}, hand-edited trades {human}, "
                f"duplicates merged {sub.checks['duplicates_merged']}, equity check: {sub.checks['equity']['status']}"
            )
        winner = detail.winner.name if detail.winner else "none"
        margin = "n/a" if detail.margin is None else f"{detail.margin:.4f}"
        print(f"week decided={detail.decided}, winner={winner}, margin={margin} points")
        print(f"model calls counted today: {services.calls_used(db)} of {settings.gemini_daily_cap}")
    for path in ("/", f"/week/{monday}", "/history", "/submit"):
        print(f"GET {path} -> {client.get(path).status_code}")


if __name__ == "__main__":
    main()
