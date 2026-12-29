"""Background jobs: reading a submission's captures, and writing a deep breakdown.

Reading takes two model calls per capture and may have to wait out a
per-minute rate limit, so it can run for a minute or more. Doing that inside
the upload request makes phones and proxies give up. Instead the upload
returns at once and the confirmation page shows progress until this finishes.

The app runs as a single process (see scripts/start.sh), so an in-memory set
is enough to know which jobs are alive. If the process restarts mid-job the
set is empty again, the page sees a job that is marked running but not alive,
and offers the player a button to read the rest.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from . import services
from .db import new_session
from .gemini import GeminiClient
from .storage import Storage

log = logging.getLogger("tradebattle.jobs")
_lock = threading.Lock()
_running: set[int] = set()


def is_running(submission_id: int) -> bool:
    with _lock:
        return submission_id in _running


def busy() -> bool:
    """Whether anything is being read or written in the background right now."""
    with _lock:
        return bool(_running or _writing)


def forget_problems() -> None:
    """Drop remembered failures (after the weeks they were about are cleared)."""
    with _lock:
        _problems.clear()


def start_reading(submission_id: int, storage: Storage, gemini: Optional[GeminiClient], groq=None,
                  after: Optional[Callable] = None) -> bool:
    """Start reading a submission's captures. Returns False if it is already being read.

    after(db, submission_id) runs once they are read, still as part of the job: the check page
    waits for it, so a day that saves itself is never shown half done."""
    with _lock:
        if submission_id in _running:
            return False
        _running.add(submission_id)

    def work() -> None:
        try:
            with new_session() as db:
                progress = services.read_captures(db, storage, gemini, submission_id, groq=groq)
                if after is not None and progress.finished:
                    after(db, submission_id)
        except Exception:  # read_captures has already recorded the failure on the submission
            log.exception("reading submission %s stopped unexpectedly", submission_id)
        finally:
            with _lock:
                _running.discard(submission_id)

    threading.Thread(target=work, name=f"read-{submission_id}", daemon=True).start()
    return True


def start_feedback(entry_id: int, gemini, groq, admin_url: str) -> None:
    """Read a feedback entry with the AI and email it to the admin, in the background."""
    from . import feedback  # here, not at the top: feedback imports nothing from jobs, but keep the graph flat
    from .config import get_settings

    def work() -> None:
        try:
            with new_session() as db:
                settings = get_settings()
                readers = [(client, services.calls_remaining(db, settings, client.provider) > 0)
                           for client in (gemini, groq) if client is not None and client.ready]
                feedback.process(db, entry_id, readers, settings, admin_url,
                                 count_call=lambda provider: services.record_call(db, provider))
        except Exception:  # noqa: BLE001 - the entry stays in the inbox either way
            log.exception("feedback %s stopped unexpectedly", entry_id)

    threading.Thread(target=work, name=f"feedback-{entry_id}", daemon=True).start()


# ---------------------------------------------------------------------------
# Written text (the weekly review, the deep breakdown): one model call each,
# which has taken minutes when Google is busy
# ---------------------------------------------------------------------------

_writing: dict[tuple, float] = {}  # key -> when it started (monotonic): (week_id, scope) or ("review", week_id)
_problems: dict[tuple, tuple[datetime, str]] = {}  # key -> (when, why the last attempt failed)


def writing_since(key: tuple) -> Optional[float]:
    """Seconds since the text for `key` started being written, or None if it is not."""
    with _lock:
        started = _writing.get(key)
    return None if started is None else time.monotonic() - started


def note_problem(key: tuple, problem: str) -> None:
    with _lock:
        _problems[key] = (datetime.now(timezone.utc), problem)


def last_problem(key: tuple, newer_than: Optional[datetime] = None, within: float = 15 * 60) -> str:
    """Why the last attempt failed, if that was recent and after the stored breakdown."""
    with _lock:
        at, problem = _problems.get(key, (None, ""))
    if not problem or at is None:
        return ""
    if (datetime.now(timezone.utc) - at).total_seconds() > within:
        return ""
    if newer_than is not None:
        stored = newer_than if newer_than.tzinfo else newer_than.replace(tzinfo=timezone.utc)
        if at < stored:
            return ""
    return problem


def start_writing(key: tuple, work: Callable[[], str]) -> bool:
    """Run `work` (which returns a problem, or "" on success) in the background.
    Returns False if the text for `key` is already being written."""
    with _lock:
        if key in _writing:
            return False
        _writing[key] = time.monotonic()
        _problems.pop(key, None)

    def run() -> None:
        try:
            problem = work()
        except Exception:  # noqa: BLE001 - the page must hear about any failure
            log.exception("writing %s stopped unexpectedly", key)
            problem = "Writing stopped unexpectedly. Try again."
        if problem:
            note_problem(key, problem)
        with _lock:
            _writing.pop(key, None)

    threading.Thread(target=run, name=f"write-{key[0]}-{key[1]}", daemon=True).start()
    return True
