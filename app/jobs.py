"""Background reading jobs: one thread per submission whose captures are being read.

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
from typing import Optional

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


def start_reading(submission_id: int, storage: Storage, gemini: Optional[GeminiClient]) -> bool:
    """Start reading a submission's captures. Returns False if it is already being read."""
    with _lock:
        if submission_id in _running:
            return False
        _running.add(submission_id)

    def work() -> None:
        try:
            with new_session() as db:
                services.read_captures(db, storage, gemini, submission_id)
        except Exception:  # read_captures has already recorded the failure on the submission
            log.exception("reading submission %s stopped unexpectedly", submission_id)
        finally:
            with _lock:
                _running.discard(submission_id)

    threading.Thread(target=work, name=f"read-{submission_id}", daemon=True).start()
    return True
