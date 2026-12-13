"""Sign-in: one passcode per player, a long-lived signed-in device per browser.

A passcode is three short words and a number ("maple-river-42"), made by the
admin and shown once. Only a scrypt hash is stored. Signing in creates a random
token: the browser keeps it in an HttpOnly cookie, the database keeps its SHA-256,
so a copy of the database signs nobody in. A device stays signed in for a year
from its last visit. A new passcode, or removing a player, signs their devices out
and removes their home-screen widget's key (app/widget.py). Someone view only
signs in like anyone else but may upload for nobody.

No web imports here: the routes and the middleware in main.py call these.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .models import Participant, Player, SignIn, WidgetKey

COOKIE = "tb_session"
LIFETIME = timedelta(days=365)
REFRESH_AFTER = timedelta(days=1)  # a visit pushes the expiry out again, at most once a day
MIN_LENGTH = 8  # a hand-chosen ADMIN_PASSCODE shorter than this is refused

# scrypt at n=2^14, r=8: about 16 MB and a few tens of milliseconds per check. Sign-in
# compares against each player in turn, which stays well under a second for a battle.
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1

# Short, common, unambiguous words: easy to read out and to type on a phone.
WORDS = """
acorn amber anchor apple arch arrow aspen atlas autumn badge bagel bamboo banjo barley basil
beach beacon bear berry birch bison blaze bloom bluff bolt bonus brave bread breeze brick
bridge brook brush bubble bucket cabin cactus camel candle canoe canyon cargo carrot castle
cedar chalk cherry chess cider cinema citrus clay cliff cloud clover coast cobalt cocoa comet
copper coral cotton crane crater creek cricket crown crystal cumin daisy dance delta denim
desert dingo dolphin domino dove dragon dune eagle echo ember emerald falcon fern ferry
fiddle field fig flame flint flute forest fossil fox frost galaxy garden garnet gecko geyser
ginger glacier globe gold grape gravel harbor harvest hazel heron hill honey horizon hornet
iceberg igloo indigo iris island ivory jacket jade jaguar jasmine jelly jungle juniper kayak
kettle kiwi koala ladder lagoon lantern laser lemon lilac lime linen lion lizard llama lobster
lotus lunar magnet mango maple marble meadow melon meteor mint mirror mocha moose moss
mountain mural nectar nest nickel noodle north nova oasis ocean olive onyx orange orbit orchid
otter owl oyster paddle panda papaya parrot pasta peach pebble pepper piano pickle pigeon pilot
pine pixel planet plum polar pony poppy prairie prism pumpkin puzzle quartz quill rabbit radar
radish rain raven reef ribbon river robin rocket rose ruby saddle saffron salmon sand satin
scarf shell sierra silver sketch sky slate snow solar spark spruce squid star stone storm
summit sunny swan tango teal temple thistle thunder tiger timber toast topaz torch tulip
tundra turtle velvet violet volcano wagon walnut walrus water willow window winter wolf zebra
""".split()


def normalise(code: str) -> str:
    """'Maple River 42', 'maple_river-42 ' and 'MAPLE-RIVER-42' are the same passcode."""
    return re.sub(r"[^a-z0-9]+", "-", code.strip().lower()).strip("-")


def generate_passcode() -> str:
    words = [secrets.choice(WORDS) for _ in range(3)]
    return "-".join(words + [str(secrets.randbelow(90) + 10)])


def hash_passcode(code: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(normalise(code).encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    encode = lambda raw: base64.b64encode(raw).decode()  # noqa: E731
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${encode(salt)}${encode(digest)}"


def verify_passcode(code: str, stored: Optional[str]) -> bool:
    if not stored or not normalise(code):
        return False
    try:
        scheme, n, r, p, salt, digest = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(normalise(code).encode(), salt=base64.b64decode(salt),
                                n=int(n), r=int(r), p=int(p), dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def safe_next(path: str) -> str:
    """Where to go after signing in: a path on this site, never another site."""
    if path.startswith("/") and not path.startswith("//") and "\\" not in path and not path.startswith("/login"):
        return path
    return "/"


# ---------------------------------------------------------------------------
# Who is signed in
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Viewer:
    """The signed-in player, detached from the database session that found them."""

    id: int
    name: str
    is_admin: bool
    accent_color: str
    view_only: bool = False  # watches the battle: every page, no uploads

    @classmethod
    def of(cls, player: Player) -> "Viewer":
        return cls(player.id, player.name, bool(player.is_admin), player.accent_color,
                   bool(player.view_only) and not player.is_admin)

    def may_act_for(self, player_id: int) -> bool:
        """Upload and confirm for this player: their own weeks, or anyone's for the admin. Never when view only."""
        return not self.view_only and (self.is_admin or self.id == player_id)


def may_sign_in(db: Session, player: Player, week_start) -> bool:
    """The admin and anyone view only, always; a player while they are still in the battle."""
    if player.is_admin or player.view_only:
        return True
    rows = db.scalars(select(Participant).where(Participant.player_id == player.id)).all()
    return any(row.left_on is None or week_start < row.left_on for row in rows)


def find_player(db: Session, code: str, week_start) -> Optional[Player]:
    """The player this passcode belongs to, if they may sign in."""
    for player in db.scalars(select(Player).where(Player.passcode_hash.is_not(None)).order_by(Player.id)):
        if verify_passcode(code, player.passcode_hash):
            return player if may_sign_in(db, player, week_start) else None
    return None


def anyone_can_sign_in(db: Session) -> bool:
    return db.scalar(select(Player.id).where(Player.passcode_hash.is_not(None)).limit(1)) is not None


def sign_in(db: Session, player: Player, device: str = "", now: Optional[datetime] = None) -> str:
    """Record a signed-in device and return the token for its cookie."""
    now = now or datetime.now(timezone.utc)
    db.execute(delete(SignIn).where(SignIn.expires_at < now))  # tidy up while we are here
    token = secrets.token_urlsafe(32)
    db.add(SignIn(player_id=player.id, token_hash=token_hash(token), created_at=now, last_seen_at=now,
                  expires_at=now + LIFETIME, device=device[:120]))
    db.commit()
    return token


def viewer_for(db: Session, token: str, week_start, now: Optional[datetime] = None) -> tuple[Optional[Viewer], bool]:
    """(the signed-in player, whether the cookie's expiry was pushed out), or (None, False)."""
    if not token:
        return None, False
    now = now or datetime.now(timezone.utc)
    row = db.scalar(select(SignIn).where(SignIn.token_hash == token_hash(token)))
    if row is None:
        return None, False
    if row.expires_at <= now or not may_sign_in(db, row.player, week_start):
        db.delete(row)
        db.commit()
        return None, False
    refreshed = False
    if now - row.last_seen_at > REFRESH_AFTER:
        row.last_seen_at, row.expires_at = now, now + LIFETIME
        db.commit()
        refreshed = True
    return Viewer.of(row.player), refreshed


def sign_out(db: Session, token: str) -> None:
    db.execute(delete(SignIn).where(SignIn.token_hash == token_hash(token)))
    db.commit()


def sign_out_everywhere(db: Session, player_id: int) -> int:
    """Sign every device of this player out, and remove their widget key. Returns how many devices there were."""
    db.execute(delete(WidgetKey).where(WidgetKey.player_id == player_id))
    result = db.execute(delete(SignIn).where(SignIn.player_id == player_id))
    return result.rowcount or 0


def set_passcode(db: Session, player: Player, code: str) -> None:
    """Give a player a new passcode. Their devices are signed out; the caller commits."""
    player.passcode_hash = hash_passcode(code)
    sign_out_everywhere(db, player.id)


# ---------------------------------------------------------------------------
# Wrong passcodes: a few tries, then a wait
# ---------------------------------------------------------------------------

def client_address(request) -> str:
    """The visitor's address, read from a header the visitor cannot write.

    In production a request passes Cloudflare, then Render's proxy, then uvicorn.
    X-Forwarded-For is not safe to read from the left: Render appends to whatever the
    visitor sent, so its first entry (which uvicorn reports as request.client.host)
    is the visitor's own choice. Checked on the live site on 2026-12-13: eleven wrong
    passcodes, each with a different made-up first entry, were never locked out.

    So: Cloudflare's CF-Connecting-IP first (Cloudflare writes it from the connection
    it accepted). Without it, the last X-Forwarded-For entry, which the nearest proxy
    added. With no proxy headers at all (local runs, tests), the connection itself.
    """
    cloudflare = request.headers.get("cf-connecting-ip", "").strip()
    if cloudflare:
        return cloudflare[:64]
    forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",")]
    forwarded = [part for part in forwarded if part]
    if forwarded:
        return forwarded[-1][:64]
    return request.client.host if request.client else "unknown"


class Throttle:
    """At most `limit` failures per key (the client's address) in `window` seconds."""

    def __init__(self, limit: int = 10, window: float = 15 * 60):
        self.limit, self.window = limit, window
        self._failures: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> deque:
        failures = self._failures[key]
        while failures and now - failures[0] > self.window:
            failures.popleft()
        return failures

    def blocked_for(self, key: str, now: Optional[float] = None) -> int:
        """Seconds until this key may try again; 0 if it may now."""
        now = time.monotonic() if now is None else now
        with self._lock:
            failures = self._recent(key, now)
            if not failures:
                del self._failures[key]  # don't keep an empty entry for every visitor
                return 0
            if len(failures) < self.limit:
                return 0
            return max(1, int(self.window - (now - failures[0])) + 1)

    def failed(self, key: str, now: Optional[float] = None) -> None:
        now = time.monotonic() if now is None else now
        with self._lock:
            self._recent(key, now).append(now)

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


throttle = Throttle()
