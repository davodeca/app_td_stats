"""Preflight: check every setting the deploy depends on, and say how to fix what is wrong.

    python -m app.doctor                       check everything (no model generation calls)
    python -m app.doctor --env-file prod.env   check the values you are about to give Render
    python -m app.doctor --model-test          also read one built-in test image (1 Gemini call, 1 Groq call if set up)
    python -m app.doctor --startup             used by scripts/start.sh before migrations

The same checks back the /status page. Nothing here ever prints a secret:
only whether a value is present and whether the service behind it answered.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError

from . import extraction
from .config import BASE_DIR, ConfigError, get_settings, normalise_database_url
from .gemini import GeminiClient, GeminiError
from .groq import GroqClient
from .storage import StorageError, get_storage

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail
    detail: str
    fix: str = ""


def on_render() -> bool:
    return bool(os.getenv("RENDER"))


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------

def _database_reason(exc: Exception) -> tuple[str, str]:
    """A driver error boiled down to (what happened, what to do). Never includes the password."""
    message = " ".join(str(getattr(exc, "orig", exc)).split())
    lowered = message.lower()
    if "password authentication failed" in lowered:
        return "The database rejected the user name or password.", "Copy the connection string from the provider again; a password with special characters must be percent-encoded."
    if "could not translate host name" in lowered or "name or service not known" in lowered or "getaddrinfo" in lowered:
        return "The host name in DATABASE_URL does not exist.", "Copy the connection string from the provider again."
    if "timeout" in lowered or "timed out" in lowered:
        return "The database did not answer within 15 seconds.", "Check the host and port; a suspended free database can need one retry to wake up."
    if "connection refused" in lowered:
        return "Nothing is listening at the host and port in DATABASE_URL.", "Locally, start it with scripts/dev_postgres.py."
    if "ssl" in lowered:
        return "The database requires an encrypted connection.", "Add ?sslmode=require to the end of DATABASE_URL."
    if "does not exist" in lowered and "database" in lowered:
        return "The database named in DATABASE_URL does not exist.", "Use the database name shown by the provider."
    return f"Could not connect: {message[:200]}", "Check DATABASE_URL against the provider's connection details."


def check_database(expect_schema: bool = True) -> Check:
    name = "Database"
    settings = get_settings()
    try:
        normalise_database_url(settings.database_url)
    except ConfigError as exc:
        return Check(name, FAIL, str(exc), "Set DATABASE_URL to the PostgreSQL connection string from Neon.")
    from .db import get_engine  # noqa: PLC0415 - only after the URL is known to be usable

    try:
        with get_engine().connect() as connection:
            connection.execute(text("select 1"))
            tables = set(inspect(connection).get_table_names())
            if not expect_schema:
                return Check(name, OK, "Connected.")
            if "alembic_version" not in tables or "players" not in tables:
                return Check(
                    name, WARN, "Connected, but the tables have not been created yet.",
                    "They are created when the server starts. Locally: python -m alembic upgrade head",
                )
            revision = connection.execute(text("select version_num from alembic_version")).scalar()
            head = _migration_head()
            if head and revision != head:
                return Check(
                    name, WARN, f"Connected. The schema is at '{revision}' but the code expects '{head}'.",
                    "Restart the server (it migrates at start), or run: python -m alembic upgrade head",
                )
            # Everyone still in the battle: (name, has a passcode, is the admin).
            players = list(connection.execute(text(
                "select p.name, p.passcode_hash is not null, p.is_admin from players p "
                "where p.is_admin or exists (select 1 from participants t where t.player_id = p.id "
                "and (t.left_on is null or t.left_on > current_date)) order by p.id"
            )))
    except SQLAlchemyError as exc:
        what, fix = _database_reason(exc)
        return Check(name, FAIL, what, fix)
    if not players:
        return Check(
            name, WARN, "Connected and migrated, but there are no players yet.",
            "The admin is created when the server starts, from SEED_PLAYER_1.",
        )
    names = ", ".join(row[0] for row in players)
    admin = next((row for row in players if row[2]), None)
    if admin is None or not admin[1]:
        return Check(
            name, WARN, f"Connected and migrated. Players: {names}. Nobody can sign in yet: the admin has no passcode.",
            "Set ADMIN_PASSCODE and restart the server.",
        )
    waiting = [row[0] for row in players if not row[1]]
    detail = f"Connected and migrated. Players: {names}."
    if waiting:
        detail += f" Without a passcode yet: {', '.join(waiting)}."
    return Check(name, OK, detail)


def _migration_head() -> Optional[str]:
    try:
        from alembic.config import Config  # noqa: PLC0415
        from alembic.script import ScriptDirectory  # noqa: PLC0415

        config = Config(str(BASE_DIR / "alembic.ini"))
        config.set_main_option("script_location", str(BASE_DIR / "migrations"))
        return ScriptDirectory.from_config(config).get_current_head()
    except Exception:  # the check is advisory; never let it break the page
        return None


def check_storage(round_trip: bool = True) -> Check:
    name = "Capture storage"
    settings = get_settings()
    if settings.storage_backend == "local":
        if on_render():
            return Check(
                name, FAIL, "Captures are being saved to the web host's disk, which Render wipes on every restart.",
                "Set STORAGE_BACKEND=s3 and the four S3_ values (DEPLOY.md step 2).",
            )
        return Check(name, OK, f"Local folder '{settings.storage_local_dir.name}' (development only).")
    try:
        storage = get_storage()
    except ConfigError as exc:
        return Check(name, FAIL, str(exc), "Fill in the missing values (DEPLOY.md step 2).")
    if not round_trip:
        return Check(name, OK, f"Bucket '{settings.s3_bucket}' is configured (not contacted).")
    key = f"_selftest/{uuid.uuid4().hex}.txt"
    payload = b"tradebattle storage self-test"
    try:
        storage.put(key, payload, "text/plain")
        intact = storage.get(key) == payload
        storage.delete(key)
    except StorageError as exc:
        return Check(name, FAIL, str(exc), "Check the bucket name, the endpoint and the access key (DEPLOY.md step 2).")
    if not intact:
        return Check(name, FAIL, "A test object came back different from what was written.", "Check the bucket endpoint.")
    return Check(name, OK, f"Wrote, read back and deleted a test object in bucket '{settings.s3_bucket}'.")


def check_ffmpeg() -> Check:
    name = "ffmpeg"
    settings = get_settings()
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        done = subprocess.run(
            [settings.ffmpeg_bin, "-version"], capture_output=True, text=True, timeout=20, creationflags=flags
        )
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is None or done.returncode != 0:
        return Check(
            name, WARN, "ffmpeg was not found, so screen recordings cannot be read. Screenshots still work.",
            "Install ffmpeg or set FFMPEG_BIN. The Docker image installs it.",
        )
    return Check(name, OK, " ".join(done.stdout.splitlines()[0].split()[:3]) if done.stdout else "available")


def make_gemini() -> GeminiClient:
    settings = get_settings()
    return GeminiClient(settings.gemini_api_key, settings.gemini_model)


def check_gemini(contact: bool = True, client: Optional[GeminiClient] = None) -> Check:
    name = "Gemini"
    client = client or make_gemini()
    if not client.api_key:
        return Check(name, FAIL, "GEMINI_API_KEY is not set, so captures cannot be read.",
                     "Create a key at aistudio.google.com and set GEMINI_API_KEY (DEPLOY.md step 3).")
    if not contact:
        if not client.model:
            return Check(name, FAIL, "GEMINI_MODEL is not set.", "Set it to a current Flash model id (DEPLOY.md step 3).")
        return Check(name, OK, f"Key and model '{client.model}' are set (not contacted).")
    ok, detail = client.check_model()
    if ok:
        return Check(name, OK, detail)
    return Check(name, FAIL, detail, "Set GEMINI_MODEL to one of the listed names, or fix the key (DEPLOY.md step 3).")


def check_groq(contact: bool = True, client: Optional[GroqClient] = None) -> Check:
    """The second reader is optional: without it Gemini reads both passes."""
    name = "Groq (second reader)"
    settings = get_settings()
    client = client or GroqClient(settings.groq_api_key, settings.groq_model)
    if not client.api_key and not client.model:
        return Check(name, WARN, "Not set up, so Gemini reads both passes and there is no stand-in when it is used up.",
                     "Create a free key at console.groq.com, set GROQ_API_KEY and GROQ_MODEL (DEPLOY.md step 3).")
    if not client.api_key or not client.model:
        missing = "GROQ_API_KEY" if not client.api_key else "GROQ_MODEL"
        return Check(name, FAIL, f"{missing} is not set, so Groq is not used.",
                     "Set both, or neither (DEPLOY.md step 3).")
    if not contact:
        return Check(name, OK, f"Key and model '{client.model}' are set (not contacted).")
    ok, detail = client.check_model()
    return Check(name, OK, detail) if ok else Check(name, FAIL, detail, "Fix GROQ_MODEL or the key (DEPLOY.md step 3).")


def check_own_keys() -> Check:
    name = "Players' own keys"
    if get_settings().key_encryption_secret:
        return Check(name, OK, "KEY_ENCRYPTION_SECRET is set, so players can save their own key when the shared ones run out.")
    return Check(name, WARN, "KEY_ENCRYPTION_SECRET is not set, so players cannot save their own key.",
                 "Set it to a long random value and never change it (Render generates one from render.yaml).")


def check_feedback_email() -> Check:
    name = "Feedback email"
    settings = get_settings()
    if settings.resend_api_key and settings.feedback_email_to:
        # The address is private: it is never printed, here or on the Status page.
        return Check(name, OK, "RESEND_API_KEY and FEEDBACK_EMAIL_TO are set (not contacted), so feedback is emailed to you.")
    missing = [n for n, v in (("RESEND_API_KEY", settings.resend_api_key),
                              ("FEEDBACK_EMAIL_TO", settings.feedback_email_to)) if not v]
    verb = "are" if len(missing) > 1 else "is"
    return Check(name, WARN, f"{' and '.join(missing)} {verb} not set, so feedback is kept on the Admin page but not emailed.",
                 "Create a free Resend account with the address you want it sent to, then set both (DEPLOY.md, step 3).")


def check_budget() -> Check:
    name = "Daily model budget"
    settings = get_settings()
    full = 2 * settings.max_images_per_submission
    groq = bool(settings.groq_api_key and settings.groq_model)
    per_day = settings.gemini_daily_cap + (settings.groq_daily_cap if groq else 0)
    detail = (
        f"Gemini {settings.gemini_daily_cap} calls a day"
        + (f", Groq {settings.groq_daily_cap}" if groq else "")
        + f"; up to {settings.max_images_per_submission} images per submission ({full} calls)."
    )
    if full > per_day:
        return Check(
            name, WARN, detail + " A full-size submission would not fit in one day.",
            "Lower MAX_IMAGES_PER_SUBMISSION or raise GEMINI_DAILY_CAP (never above your tier's daily limit).",
        )
    return Check(name, OK, detail)


def check_timezone() -> Check:
    name = "Timezone"
    zone = get_settings().app_timezone
    try:
        now = datetime.now(ZoneInfo(zone))
    except (ZoneInfoNotFoundError, ValueError):
        return Check(
            name, WARN, f"APP_TIMEZONE '{zone}' is not a known timezone, so UTC is used.",
            "Use an IANA name such as Europe/London or America/New_York.",
        )
    return Check(name, OK, f"{zone}: it is {now:%A %H:%M} there; weeks close on Sunday at midnight.")


def run_checks(contact: bool = True) -> list[Check]:
    """Every check, in the order a deploy depends on them. `contact=False` skips
    the calls to the bucket and to Google and only looks at what is configured."""
    return [
        check_database(),
        check_storage(round_trip=contact),
        check_gemini(contact=contact),
        check_groq(contact=contact),
        check_own_keys(),
        check_feedback_email(),
        check_budget(),
        check_ffmpeg(),
        check_timezone(),
    ]


# ---------------------------------------------------------------------------
# One real read of a known image: proves the prompt, schema and model work together
# ---------------------------------------------------------------------------

SELFTEST_HEADERS = ["Symbol", "Side", "Type", "Qty", "Fill Price", "Commission", "Status", "Closing Time", "Order ID"]
SELFTEST_ROWS = [
    ["AAPL", "Sell", "Market", "100", "232.10", "1.00", "Filled", "2026-01-15 15:30:12", "2001234576"],
    ["TSLA", "Buy", "Limit", "50", "341.20", "1.00", "Filled", "2026-01-15 14:02:44", "2001234570"],
    ["MSFT", "Sell", "Market", "80", "415.25", "1.00", "Filled", "2026-01-14 16:45:03", "2001234561"],
]
_SELFTEST_FIELDS = ["symbol", "side", "order_type", "qty", "fill_price", "commission", "status", "closing_time", "order_id"]


def selftest_image() -> Image.Image:
    """A small drawn History table with known contents."""
    image = Image.new("RGB", (1600, 760), (19, 23, 34))
    pen = ImageDraw.Draw(image)
    xs = [24, 170, 270, 400, 500, 680, 850, 1000, 1330]
    pen.text((24, 34), "History", font=ImageFont.load_default(size=26), fill=(209, 212, 220))
    for x, header in zip(xs, SELFTEST_HEADERS):
        pen.text((x, 104), header, font=ImageFont.load_default(size=20), fill=(120, 123, 134))
    for index, row in enumerate(SELFTEST_ROWS):
        y = 150 + index * 72
        for x, cell in zip(xs, row):
            pen.text((x, y + 20), cell, font=ImageFont.load_default(size=24), fill=(209, 212, 220))
        pen.line([(0, y + 71), (1600, y + 71)], fill=(42, 46, 57), width=1)
    return image


def model_test(client=None, name: str = "Model read test", reader: str = "gemini") -> Check:
    """Send the built-in test image through the real extraction call (one model call).

    reader is "gemini" or "groq": the same test, with that service's advice when it fails.
    """
    import io  # noqa: PLC0415

    groq = reader == "groq"
    client = client or make_gemini()
    buffer = io.BytesIO()
    selftest_image().save(buffer, format="PNG")
    try:
        reading = client.extract(
            buffer.getvalue(), "image/png", extraction.EXTRACTION_INSTRUCTION, extraction.response_schema(),
            patient=False,
        )
    except GeminiError as exc:
        fixes = {
            "rate_limited": "Wait a minute and try again.",
            "network": "Google's service is busy or unreachable for the moment. Wait a minute and try again; "
                       "real submissions wait and retry by themselves.",
            "quota_exhausted": "Try again after midnight Pacific time, or use a model with a larger free quota.",
            "model_not_found": "Set GEMINI_MODEL to a current Flash model id.",
            "not_configured": "Set GEMINI_API_KEY and GEMINI_MODEL on the server.",
        }
        if groq:
            fixes.update({
                "network": "Groq is busy or unreachable for the moment. Wait a minute and try again; "
                           "real submissions wait and retry by themselves.",
                "quota_exhausted": "Try again tomorrow, or pick another vision model for GROQ_MODEL.",
                "model_not_found": "Set GROQ_MODEL to a current vision model id (console.groq.com/docs/vision).",
                "not_configured": "Set GROQ_API_KEY and GROQ_MODEL on the server.",
            })
        fix = fixes.get(exc.kind, "If this mentions the schema, JSON or the request, this model may not take "
                                  "images or JSON output: pick another vision model."
                        if groq else
                        "If this mentions the schema or the request, tell whoever maintains the app: the API has changed.")
        return Check(name, FAIL, str(exc), fix)
    rows = reading.get("rows") or []
    wrong: list[str] = []
    for number, expected in enumerate(SELFTEST_ROWS, 1):
        got = rows[number - 1] if number <= len(rows) else {}
        for field_name, want in zip(_SELFTEST_FIELDS, expected):
            try:
                same = extraction.normalise(field_name, got.get(field_name)) == extraction.normalise(field_name, want)
            except extraction.Unparseable:
                same = False
            if not same:
                wrong.append(f"row {number} {field_name}: read {got.get(field_name)!r}, image shows {want!r}")
    if len(rows) != len(SELFTEST_ROWS):
        wrong.insert(0, f"read {len(rows)} rows, image has {len(SELFTEST_ROWS)}")
    if wrong:
        return Check(
            name, WARN, "The model answered in the right shape but misread the test image: " + "; ".join(wrong[:4]) + ".",
            "Real submissions are read twice and cross-checked, so this is caught, but expect more cells to confirm. "
            + ("Another vision model may read more accurately." if groq else "A stronger Flash model reads more accurately."),
        )
    return Check(name, OK, f"The model read all {len(SELFTEST_ROWS)} rows of the test image correctly.")


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

LABEL = {OK: "[ OK ]", WARN: "[WARN]", FAIL: "[FAIL]"}


def report(checks: list[Check]) -> None:
    width = max(len(check.name) for check in checks)
    for check in checks:
        print(f"{LABEL[check.status]} {check.name.ljust(width)}  {check.detail}")
        if check.fix and check.status != OK:
            print(f"       {' ' * width}  fix: {check.fix}")


def _load_env_file(path: str) -> None:
    from dotenv import load_dotenv  # noqa: PLC0415

    from . import config, db  # noqa: PLC0415

    if not Path(path).is_file():
        sys.exit(f"{path} does not exist.")
    load_dotenv(path, override=True)
    config.get_settings.cache_clear()
    db.get_engine.cache_clear()
    db._session_factory.cache_clear()


def main() -> None:
    parser = argparse.ArgumentParser(description="Check the settings TradeBattle depends on.")
    parser.add_argument("--env-file", help="check the values in this file instead of .env (for example prod.env)")
    parser.add_argument("--model-test", action="store_true",
                        help="also read one built-in test image (1 Gemini call, and 1 Groq call if Groq is set up)")
    parser.add_argument("--startup", action="store_true", help="server start: fail only if the database is unusable")
    args = parser.parse_args()
    if args.env_file:
        _load_env_file(args.env_file)

    if args.startup:
        database = check_database(expect_schema=False)
        others = [check_storage(round_trip=False), check_gemini(contact=False), check_groq(contact=False),
                  check_own_keys(), check_feedback_email(), check_timezone()]
        report([database] + others)
        if database.status == FAIL:
            print("\nCannot start: the database is not usable. Fix DATABASE_URL and redeploy.", flush=True)
            sys.exit(1)
        sys.stdout.flush()
        return

    checks = run_checks(contact=True)
    if args.model_test:
        gemini = next(check for check in checks if check.name == "Gemini")
        if gemini.status == OK:
            checks.append(model_test())
        else:
            checks.append(Check("Model read test", WARN, "Skipped: fix the Gemini settings first."))
        groq = next(check for check in checks if check.name == "Groq (second reader)")
        if groq.status == OK:  # set up and the model exists; not set up is only a warning, so no test
            settings = get_settings()
            checks.append(model_test(GroqClient(settings.groq_api_key, settings.groq_model), "Groq read test", "groq"))
    report(checks)
    failed = [check.name for check in checks if check.status == FAIL]
    if failed:
        print(f"\nNot ready: {', '.join(failed)}.")
        sys.exit(1)
    print("\nReady." if all(c.status == OK for c in checks) else "\nUsable, with the warnings above.")


if __name__ == "__main__":
    main()
