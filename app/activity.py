"""The activity log: one line for every sign-in, sign-out, key change and admin action.

It goes to the server log (Render's Logs tab keeps it), so that if something odd happens,
"who did what, from where, and when" has an answer. It never holds a passcode, a sign-in
token or an API key, only who acted, on whom, and the address the request came from.

    2026-12-13 03:10:02 activity sign-in player=2 name="Sam" from="203.0.113.7"
    2026-12-13 03:11:40 activity sign-in-refused reason="wrong passcode" from="203.0.113.7"
    2026-12-13 03:15:09 activity admin-new-passcode by="David" player=2 name="Sam" from="203.0.113.7"

The address is the one auth.client_address picks (Cloudflare's header, not the visitor's),
and it is still quoted like any text.
"""
from __future__ import annotations

import json
import logging
import sys
from collections import deque
from datetime import datetime, timezone
from typing import Optional

from starlette.requests import Request

from .auth import client_address

# The newest lines, for the admin's Record page. In memory, so they start over with the server.
recent: deque[tuple[datetime, str, dict, str]] = deque(maxlen=200)

log = logging.getLogger("tradebattle.activity")
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s activity %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)


def _value(value: object) -> str:
    """Numbers as they are; text in quotes with newlines and quotes escaped, so a player
    named 'x\\nsign-in player=1' cannot forge a second line."""
    if isinstance(value, bool) or value is None:
        return json.dumps(value)
    if isinstance(value, int):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)


def address(request: Optional[Request]) -> str:
    """The caller's address, the same one the wrong-passcode limit counts by."""
    if request is None:
        return "unknown"
    return client_address(request)


def record(event: str, request: Optional[Request] = None, **details: object) -> None:
    """Write one line: the event, then each detail as key=value, then where it came from."""
    recent.append((datetime.now(timezone.utc), event, details, address(request) if request is not None else ""))
    parts = [event] + [f"{key}={_value(value)}" for key, value in details.items()]
    if request is not None:
        parts.append(f"from={_value(address(request))}")
    log.info(" ".join(parts))
