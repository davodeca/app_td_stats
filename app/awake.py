"""Keep the server awake in the hours people use it.

Render's free plan stops the server after 15 minutes without a visit, and the next visit
then waits about 45 seconds while it starts again. So the server visits itself every
10 minutes through its public address, which Render counts as a visit, and stays up.

At night (01:00 to 06:00 in the battle's timezone) it stops visiting and the server
sleeps. That keeps the month at about 590 of the free plan's 750 hours: running all the
time would take 744, and Render stops every free service in the account for the rest of
the month once the 750 are spent. The first visit after the night wakes it once.

Only on Render, which gives every web service its address in RENDER_EXTERNAL_URL: on a
laptop and in tests nothing starts. KEEP_AWAKE=0 in Render's environment turns it off.
/healthz is the address visited because it answers without touching the database, so
Neon can still pause when nobody is playing.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from datetime import datetime
from typing import Callable, Mapping, Optional

import httpx

from . import services

EVERY_SECONDS = 10 * 60       # well inside Render's 15 minutes
QUIET_FROM, QUIET_UNTIL = 1, 6  # hours in the battle's timezone when the server may sleep

log = logging.getLogger("tradebattle.awake")
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s awake %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)


def waking_hours(moment: datetime) -> bool:
    return not (QUIET_FROM <= moment.hour < QUIET_UNTIL)


def ping(base_url: str, get: Callable = httpx.get) -> bool:
    try:
        return get(base_url + "/healthz", timeout=30).status_code == 200
    except httpx.HTTPError:
        return False


def keep_awake(base_url: str, now: Callable[[], datetime], sleep: Callable[[float], None] = time.sleep,
               get: Callable = httpx.get) -> None:
    missed = 0
    while True:
        sleep(EVERY_SECONDS)
        if not waking_hours(now()):
            continue
        if ping(base_url, get):
            missed = 0
            continue
        missed += 1
        if missed in (1, 6):  # once, then once an hour later: enough to notice, not a flood
            log.warning("could not reach %s/healthz (%d in a row)", base_url, missed)


def start(environ: Mapping[str, str] = os.environ) -> Optional[threading.Thread]:
    base_url = environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    if not base_url.startswith("https://") or environ.get("KEEP_AWAKE", "").strip() == "0":
        return None
    zone = services.app_tz()
    thread = threading.Thread(target=keep_awake, args=(base_url, lambda: datetime.now(zone)),
                              name="keep-awake", daemon=True)
    thread.start()
    log.info("on: visits %s/healthz every %d minutes, quiet %02d:00 to %02d:00 %s",
             base_url, EVERY_SECONDS // 60, QUIET_FROM, QUIET_UNTIL, zone.key)
    return thread
