"""Environment-driven settings. Read once; no web imports here."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


class ConfigError(RuntimeError):
    """A required setting is missing or unusable."""


def normalise_database_url(url: str) -> str:
    """Accept the URL forms Neon/Supabase hand out and select the psycopg 3 driver.

    SQLite is refused on purpose: the deploy target has no persistent disk, so a
    local database file would be wiped on every restart (spec section 2).
    """
    url = url.strip()
    if not url:
        raise ConfigError("DATABASE_URL is not set. Point it at a PostgreSQL database.")
    scheme, sep, rest = url.partition("://")
    if not sep:
        raise ConfigError("DATABASE_URL is not a URL.")
    if scheme in ("postgres", "postgresql", "postgresql+psycopg"):
        return "postgresql+psycopg://" + rest
    raise ConfigError(
        f"DATABASE_URL uses '{scheme}', but this app only supports PostgreSQL."
    )


def _int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    return int(raw) if raw else default


@dataclass(frozen=True)
class Settings:
    # Secrets and the admin's address are left out of repr(), so a traceback or a log line
    # that prints the settings never shows them.
    database_url: str = field(repr=False)
    gemini_api_key: str = field(repr=False)
    gemini_model: str
    gemini_daily_cap: int
    groq_api_key: str = field(repr=False)
    groq_model: str
    groq_daily_cap: int
    key_encryption_secret: str = field(repr=False)
    resend_api_key: str = field(repr=False)
    feedback_email_to: str = field(repr=False)
    feedback_email_from: str
    storage_backend: str
    storage_local_dir: Path
    s3_endpoint_url: str
    s3_bucket: str
    s3_access_key_id: str = field(repr=False)
    s3_secret_access_key: str = field(repr=False)
    s3_region: str
    app_timezone: str
    max_images_per_submission: int
    max_video_frames: int
    video_fps: int
    max_upload_mb: int
    ffmpeg_bin: str
    admin_passcode: str = field(repr=False)


@lru_cache
def get_settings() -> Settings:
    return Settings(
        database_url=os.getenv("DATABASE_URL", ""),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        # No default model: Flash model ids are retired too often for a guess to be safe.
        gemini_model=os.getenv("GEMINI_MODEL", "").strip(),
        # Free Flash tiers have been as low as 20 requests per day; stay under that.
        gemini_daily_cap=_int("GEMINI_DAILY_CAP", 18),
        # The second reader. Optional: without it Gemini reads both passes, as before.
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        # No default model either: a vision model id from console.groq.com/docs/vision.
        groq_model=os.getenv("GROQ_MODEL", "").strip(),
        # Groq's free tier allows about 1,000 requests a day per model; stay well under it.
        groq_daily_cap=_int("GROQ_DAILY_CAP", 300),
        # Encrypts players' own API keys in the database (app/keys.py). Without it they cannot be saved.
        key_encryption_secret=os.getenv("KEY_ENCRYPTION_SECRET", "").strip(),
        # Feedback email (app/feedback.py), sent through Resend. The address is private:
        # it lives only here, in the environment, and is never shown on a page or logged.
        resend_api_key=os.getenv("RESEND_API_KEY", "").strip(),
        feedback_email_to=os.getenv("FEEDBACK_EMAIL_TO", "").strip(),
        # Resend's shared test sender delivers only to the Resend account's own address,
        # which is exactly the admin's case. A verified domain of your own can replace it.
        feedback_email_from=os.getenv("FEEDBACK_EMAIL_FROM", "").strip() or "TradeBattle <onboarding@resend.dev>",
        storage_backend=os.getenv("STORAGE_BACKEND", "local").strip().lower(),
        storage_local_dir=Path(os.getenv("STORAGE_LOCAL_DIR", str(BASE_DIR / "storage"))),
        s3_endpoint_url=os.getenv("S3_ENDPOINT_URL", "").strip(),
        s3_bucket=os.getenv("S3_BUCKET", "").strip(),
        s3_access_key_id=os.getenv("S3_ACCESS_KEY_ID", "").strip(),
        s3_secret_access_key=os.getenv("S3_SECRET_ACCESS_KEY", "").strip(),
        s3_region=os.getenv("S3_REGION", "auto").strip(),
        app_timezone=os.getenv("APP_TIMEZONE", "UTC").strip() or "UTC",
        # Two model calls per image, so 8 images fit inside the default daily cap.
        max_images_per_submission=_int("MAX_IMAGES_PER_SUBMISSION", 8),
        # Frames looked at per second of a recording (small and grey: only the picked
        # screenfuls are taken at full size), and the cap: 480 at 4 per second is 2 minutes.
        max_video_frames=_int("MAX_VIDEO_FRAMES", 480),
        video_fps=_int("VIDEO_FPS", 4),
        max_upload_mb=_int("MAX_UPLOAD_MB", 60),
        ffmpeg_bin=os.getenv("FFMPEG_BIN", "").strip() or (shutil.which("ffmpeg") or "ffmpeg"),
        # The admin's passcode, applied at every start (app/seed.py). Changing it and
        # restarting is how the admin gets back in; it signs the admin's devices out.
        admin_passcode=os.getenv("ADMIN_PASSCODE", "").strip(),
    )
