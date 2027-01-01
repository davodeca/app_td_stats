"""Push alerts: a notification and a badge on the app icon, even when the app is closed.

Standard Web Push (RFC 8030). The message is encrypted for the one device it goes to
(RFC 8291, aes128gcm) and the server signs each request with its own key pair (VAPID,
RFC 8292). No third-party service or package: the browser's own push service (Google's
for Chrome and the Android app, Apple's for a Home Screen app on iPhone) carries it, and
`cryptography` does the maths.

Six alerts, each of which a player can turn off on the Alerts page:
- closing: Sunday from 18:00 in the battle's timezone, to players whose week has no return yet;
- overtaken: someone's confirmed week put them above you;
- submitted: someone saved trades, or their week;
- results: the week's winner, the morning after it closes, once everyone's return is in;
- market: the weekly vote opens, is about to close, or is decided (app/voting.py);
- message: something the admin wrote (Admin, App or a player's page).

The first five keep to the hours the admin set (Admin, App; 08:00 to 22:00 unless changed).

A device subscribes only after a tap, when the browser asks for permission. The key pair is
made by the server the first time it is needed and kept in the database (app_secrets):
every subscription is bound to its public half, so it never changes.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import struct
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable, Iterable, Mapping, Optional, Sequence
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import control, present, services, voting
from .models import AppSecret, Player, PushSent, PushSubscription, Submission, Week

log = logging.getLogger("tradebattle.push")
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s push %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)

# kind -> (name on the Alerts page, what it is)
KINDS: dict[str, tuple[str, str]] = {
    "closing": ("Week closing soon", "Sunday at 18:00, while your week has no return yet."),
    "overtaken": ("You were overtaken", "When someone's week moves above yours."),
    "submitted": ("Someone submitted", "When another player saves trades or their week."),
    "results": ("Week results", "Who won, the morning after the week closes."),
    "market": ("Market vote", "When voting opens, before it closes, and what won."),
    "message": ("Messages from the admin", "What the person who runs the battle wants you to know."),
}

# Push services a subscription may point at. Anything else is refused, so a player cannot
# make the server send requests to an address of their choosing.
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "push.apple.com",
              "push.services.mozilla.com", "notify.windows.com")
MAX_DEVICES = 8  # per player; the oldest goes when a ninth subscribes
RECORD_SIZE = 4096
RESULTS_WITHIN = timedelta(days=8)  # an older week is never announced
LAST_CALL = timedelta(hours=15)  # before voting closes: Sunday evening for a Monday morning
CLOCK_SECONDS = 5 * 60


# ---------------------------------------------------------------------------
# Encoding and the two RFCs
# ---------------------------------------------------------------------------

def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_\-]*={0,2}", text):
        raise ValueError("not base64url")
    text = text.rstrip("=")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    """HKDF-SHA256 for one block (every length here is at most 32 bytes)."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: Optional[bytes] = None,
            sender: Optional[ec.EllipticCurvePrivateKey] = None) -> bytes:
    """The request body for one device (RFC 8291): readable only with that device's private key."""
    receiver_point = unb64u(p256dh)
    receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver_point)
    secret = unb64u(auth)
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    sender_point = _point(sender.public_key())
    shared = sender.exchange(ec.ECDH(), receiver)
    ikm = _hkdf(secret, shared, b"WebPush: info\x00" + receiver_point + sender_point, 32)
    salt = salt if salt is not None else os.urandom(16)
    key = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    if len(payload) + 1 + 16 > RECORD_SIZE:
        raise ValueError("the alert is too long for one record")
    sealed = AESGCM(key).encrypt(nonce, payload + b"\x02", None)  # 0x02: the last (and only) record
    return salt + struct.pack("!IB", RECORD_SIZE, len(sender_point)) + sender_point + sealed


def vapid_token(endpoint: str, key: ec.EllipticCurvePrivateKey, subject: str, now: Optional[int] = None) -> str:
    """The signed claim that this server sends the request (RFC 8292), valid for 12 hours."""
    parts = urlsplit(endpoint)
    now = int(time.time()) if now is None else now
    header = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(json.dumps({"aud": f"{parts.scheme}://{parts.netloc}", "exp": now + 12 * 3600,
                              "sub": subject}, separators=(",", ":")).encode())
    signed_part = f"{header}.{claims}"
    r, s = decode_dss_signature(key.sign(signed_part.encode(), ec.ECDSA(hashes.SHA256())))
    return f"{signed_part}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def subject() -> str:
    """Who the push services can contact about this sender: the site itself (never an email)."""
    site = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    return site if site.startswith("https://") else "https://tradebattle.invalid"


# ---------------------------------------------------------------------------
# The server's key pair
# ---------------------------------------------------------------------------

def _load(value: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(unb64u(value), "big"), ec.SECP256R1())


def server_key(db: Session) -> ec.EllipticCurvePrivateKey:
    """Made once, then always the same: every subscription is bound to its public half."""
    row = db.get(AppSecret, "vapid")
    if row is None:
        made = ec.generate_private_key(ec.SECP256R1())
        db.add(AppSecret(name="vapid", value=b64u(made.private_numbers().private_value.to_bytes(32, "big"))))
        try:
            db.commit()
        except IntegrityError:  # another request made it first: use theirs
            db.rollback()
        row = db.get(AppSecret, "vapid")
    return _load(row.value)


def public_key(db: Session) -> str:
    """What the browser subscribes with (applicationServerKey), base64url."""
    return b64u(_point(server_key(db).public_key()))


# ---------------------------------------------------------------------------
# Devices and preferences
# ---------------------------------------------------------------------------

def push_host_ok(endpoint: str) -> bool:
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return (parts.scheme == "https" and parts.port in (None, 443) and not parts.username
            and any(host == h or host.endswith("." + h) for h in PUSH_HOSTS))


def parse_subscription(data: object) -> Optional[tuple[str, str, str]]:
    """(endpoint, p256dh, auth) from the browser's PushSubscription JSON, or None if anything is off."""
    if not isinstance(data, Mapping):
        return None
    endpoint, keys = data.get("endpoint"), data.get("keys")
    if not isinstance(endpoint, str) or len(endpoint) > 800 or not push_host_ok(endpoint):
        return None
    if not isinstance(keys, Mapping):
        return None
    p256dh, auth = keys.get("p256dh"), keys.get("auth")
    try:
        point = unb64u(p256dh)
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
        if len(point) != 65 or len(unb64u(auth)) != 16:
            return None
    except (ValueError, TypeError):
        return None
    return endpoint, p256dh.rstrip("="), auth.rstrip("=")


def subscribe(db: Session, player_id: int, endpoint: str, p256dh: str, auth: str, device: str = "") -> PushSubscription:
    """Add this device, or hand it to this player if someone else subscribed it before."""
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == endpoint))
    if sub is None:
        sub = PushSubscription(endpoint=endpoint, player_id=player_id, p256dh=p256dh, auth=auth)
        db.add(sub)
    sub.player_id, sub.p256dh, sub.auth, sub.device = player_id, p256dh, auth, device[:120]
    db.flush()
    devices = list(db.scalars(select(PushSubscription).where(PushSubscription.player_id == player_id)
                              .order_by(PushSubscription.created_at.desc(), PushSubscription.id.desc())))
    for old in devices[MAX_DEVICES:]:
        db.delete(old)
    db.commit()
    return sub


def known(db: Session, player_id: int, endpoint: str, p256dh: str, auth: str) -> bool:
    """This device is already this player's, with these keys: nothing to add or record."""
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == endpoint))
    return sub is not None and sub.player_id == player_id and sub.p256dh == p256dh and sub.auth == auth


def unsubscribe(db: Session, player_id: int, endpoint: str) -> bool:
    gone = db.execute(delete(PushSubscription).where(
        PushSubscription.player_id == player_id, PushSubscription.endpoint == endpoint)).rowcount
    db.commit()
    return bool(gone)


def devices(db: Session, player_id: int) -> list[PushSubscription]:
    return list(db.scalars(select(PushSubscription).where(PushSubscription.player_id == player_id)
                           .order_by(PushSubscription.created_at)))


def turned_off(player: Player) -> set[str]:
    return {kind for kind in (player.alerts_off or "").split(",") if kind in KINDS}


def wants(player: Player, kind: str) -> bool:
    return kind not in turned_off(player)


def save_choices(db: Session, player: Player, on: Iterable[str]) -> None:
    keep = set(on)
    player.alerts_off = ",".join(kind for kind in KINDS if kind not in keep)
    db.commit()


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Alert:
    kind: str
    title: str
    body: str
    url: str  # a path on this site, opened by a tap on the notification
    tag: str  # a newer alert with the same tag replaces the older one on the phone
    ttl: int = 24 * 3600  # how long the push service keeps it for a phone that is off


@dataclass(frozen=True)
class Delivery:
    """Plain values only, so a background thread can send it after the request's session closed."""
    endpoint: str
    p256dh: str
    auth: str
    alert: Alert


def deliveries(db: Session, players: Iterable[Player], alert: Alert) -> list[Delivery]:
    app = control.rules(db).app
    if alert.kind in app["alerts_off"] or app["closed"] and alert.kind in control.ALERTS:
        return []  # the admin turned this one off, or the whole app is closed; the admin's own messages still go
    ids = [p.id for p in players if wants(p, alert.kind)]
    if not ids:
        return []
    subs = db.scalars(select(PushSubscription).where(PushSubscription.player_id.in_(ids)))
    return [Delivery(s.endpoint, s.p256dh, s.auth, alert) for s in subs]


def payload(alert: Alert) -> bytes:
    return json.dumps({"title": alert.title, "body": alert.body, "url": alert.url, "tag": alert.tag,
                       "kind": alert.kind}, separators=(",", ":")).encode()


def send_one(delivery: Delivery, key: ec.EllipticCurvePrivateKey, post: Callable = httpx.post) -> int:
    """One request to the device's push service. Returns its HTTP status (0: it could not be reached)."""
    alert = delivery.alert
    headers = {
        "Authorization": f"vapid t={vapid_token(delivery.endpoint, key, subject())}, k={b64u(_point(key.public_key()))}",
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(max(0, alert.ttl)),
        "Urgency": "normal",
        "Topic": re.sub(r"[^A-Za-z0-9_-]", "", alert.tag)[:32] or alert.kind,
    }
    try:
        response = post(delivery.endpoint, content=encrypt(payload(alert), delivery.p256dh, delivery.auth),
                        headers=headers, timeout=15)
    except httpx.HTTPError:
        return 0
    return response.status_code


def deliver(items: Sequence[Delivery], key: ec.EllipticCurvePrivateKey, new_session: Callable,
            post: Callable = httpx.post) -> dict[str, int]:
    """Send each alert. A device the push service says is gone (404, 410) is removed."""
    statuses: dict[str, int] = {}
    gone: list[str] = []
    for item in items:
        status = send_one(item, key, post)
        statuses[item.endpoint] = status
        if status in (404, 410):
            gone.append(item.endpoint)
        elif not 200 <= status < 300:
            log.warning("%s alert to %s: HTTP %s", item.alert.kind, urlsplit(item.endpoint).hostname, status)
    ok = [e for e, status in statuses.items() if 200 <= status < 300]
    if gone or ok:
        with new_session() as db:
            if gone:
                db.execute(delete(PushSubscription).where(PushSubscription.endpoint.in_(gone)))
            if ok:
                for sub in db.scalars(select(PushSubscription).where(PushSubscription.endpoint.in_(ok))):
                    sub.last_sent_at = datetime.now(timezone.utc)
            db.commit()
    if items:
        log.info("%d alert(s) sent, %d delivered, %d device(s) gone", len(items), len(ok), len(gone))
    return statuses


# Tests set this to False to send at once instead of from a background thread.
IN_BACKGROUND = True


def message(db: Session, players: Sequence[Player], title: str, body: str, url: str = "/", tag: str = "message") -> int:
    """Something the admin wrote, to every device of these players that takes messages. How many it went to."""
    items = deliveries(db, players, Alert("message", title, body[:200], url, tag, ttl=24 * 3600))
    dispatch(db, items)
    return len(items)


def dispatch(db: Session, items: Sequence[Delivery]) -> None:
    """Send without holding up the page that caused the alert (its own session, in a thread)."""
    if not items:
        return
    key = server_key(db)
    if IN_BACKGROUND:
        from .db import new_session
        threading.Thread(target=deliver, args=(list(items), key, new_session), name="push", daemon=True).start()
    else:
        deliver(list(items), key, lambda: contextlib.nullcontext(db))


# ---------------------------------------------------------------------------
# The alerts
# ---------------------------------------------------------------------------

def standings(db: Session, week: Week) -> dict[int, Optional[Decimal]]:
    """Each player's return in this week, None where it is not in yet."""
    ctx = services.load_context(db, on=week.week_start)
    if ctx is None:
        return {}
    index = next((i for i, w in enumerate(ctx.weeks) if w.id == week.id), None)
    if index is None:
        return {}
    data = services.load_season(db, ctx)
    return {pid: p.chain[index].return_pct for pid, p in data.summary.players.items() if index < len(p.chain)}


def week_url(week: Week) -> str:
    return f"/week/{week.week_start.isoformat()}"


def after_confirm(db: Session, submission: Submission, before: Mapping[int, Optional[Decimal]]) -> list[Delivery]:
    """Alerts for the other players once a player confirms an upload: who passed whom, who saved what."""
    week, me = submission.week, submission.player
    ctx = services.load_context(db, on=week.week_start)
    if ctx is None:
        return []
    after = standings(db, week)
    number = ctx.number(week)
    mine = after.get(me.id)
    days = (submission.checks or {}).get("days") or [{}]
    added = days[-1].get("added") or 0
    items: list[Delivery] = []
    for other in ctx.roster(week):
        if other.id == me.id:
            continue
        theirs, theirs_before, mine_before = after.get(other.id), before.get(other.id), before.get(me.id)
        passed = (mine is not None and theirs is not None and theirs_before is not None and mine > theirs
                  and (mine_before is None or mine_before <= theirs_before))
        if passed and wants(other, "overtaken"):
            alert = Alert("overtaken", f"{me.name} passed you",
                          f"Week {number}: {me.name} {present.pct(mine)}, you {present.pct(theirs)}.",
                          week_url(week), f"passed-{week.id}")
        elif submission.finished:
            alert = Alert("submitted", f"{me.name} saved their week", f"Week {number}: {present.pct(mine)}.",
                          week_url(week), f"saved-{me.id}-{week.id}")
        else:
            trades = present.plural(added, "trade") if added else "Their trades"
            alert = Alert("submitted", f"{me.name} added trades",
                          f"{trades} for week {number}. Their return comes with a day saved with its equity.",
                          week_url(week), f"saved-{me.id}-{week.id}")
        items.extend(deliveries(db, [other], alert))
    return items


def claim(db: Session, key: str) -> bool:
    """True once per key, ever: the clock's alerts go out a single time even across restarts."""
    db.add(PushSent(key=key))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return False
    return True


def awake(ctx: services.Context, local: datetime) -> bool:
    """Whether the clock may send now: between the hours the admin set (8 to 22 unless changed)."""
    return ctx.rules.app["alerts_from"] <= local.hour < ctx.rules.app["alerts_to"]


def due(db: Session, now: datetime) -> list[Delivery]:
    """The clock's alerts that are due at `now`: week closing soon, and last week's results."""
    zone = services.app_tz()
    local = now.astimezone(zone)
    ctx = services.load_context(db, on=local.date())
    if ctx is None:
        return []
    items: list[Delivery] = []
    data = services.load_season(db, ctx)

    week = ctx.current
    close = services.week_close(week)
    if close - timedelta(hours=ctx.rules.app["closing_hours"]) <= now < close and claim(db, f"closing:{week.id}"):
        waiting = [p for p in ctx.roster(week) if not p.view_only and (p.id, week.id) not in data.confirmed]
        number = ctx.number(week)
        hours = max(1, round((close - now).total_seconds() / 3600))
        alert = Alert("closing", f"Week {number} closes tonight",
                      f"In about {present.plural(hours, 'hour')}, at midnight. Your return is not in yet.",
                      "/submit", f"closing-{week.id}", ttl=int((close - now).total_seconds()))
        items.extend(deliveries(db, waiting, alert))

    closed = [(i, w) for i, w in enumerate(ctx.weeks) if services.week_close(w) <= now]
    if closed and awake(ctx, local):
        index, last = closed[-1]
        if (now - services.week_close(last) < RESULTS_WITHIN and data.summary.final[index]
                and claim(db, f"results:{last.id}")):
            detail = services.week_detail(db, data, last)
            number = ctx.number(last)
            if detail.named:
                who = f"{detail.winner.name} won" if detail.winner else "no winner"
                alert = Alert("results", f"Week {number}: {who}", f"The admin decided: {detail.named}", week_url(last), f"results-{last.id}")
            elif detail.winner is not None:
                best = next(pw for pw in detail.players if pw.player.id == detail.winner.id)
                margin = present.signed(detail.margin).lstrip("+")
                body = f"{present.pct(best.ret.return_pct)}, " + (
                    f"{margin} points ahead of the next best." if detail.margin is not None else present.result(detail).split(", ", 1)[1] + ".")
                alert = Alert("results", f"Week {number}: {detail.winner.name} won", body, week_url(last),
                              f"results-{last.id}")
            else:
                alert = Alert("results", f"Week {number}: no winner", present.result(detail) + ".",
                              week_url(last), f"results-{last.id}")
            items.extend(deliveries(db, ctx.roster(last), alert))
    items.extend(market_due(db, ctx, now))
    return items


def market_due(db: Session, ctx: services.Context, now: datetime) -> list[Delivery]:
    """The market vote's alerts, in waking hours only: it opened, it closes soon, what it decided."""
    zone = services.app_tz()
    book = voting.load(db, ctx.season)
    voting.settle(db, ctx, book, now, zone)
    if not awake(ctx, now.astimezone(zone)):
        return []
    items: list[Delivery] = []
    vote = voting.current(db, ctx, book, now, zone)
    if vote is not None and vote.state == "open" and vote.waiting:
        until, tag = present.weekday_time(vote.closes, zone, now), f"vote-{vote.week_start}"
        left = int((vote.closes - now).total_seconds())
        if vote.closes - LAST_CALL <= now and claim(db, f"vote-last:{ctx.season.id}:{vote.week_start}:{vote.closes:%d%H%M}"):
            items.extend(deliveries(db, vote.waiting, Alert("market", "Last call for your vote",
                                    f"Which market counts in week {vote.number}? Voting closes {until}.", "/market", tag, left)))
        elif now < vote.closes - LAST_CALL and claim(db, f"vote-open:{ctx.season.id}:{vote.week_start}"):
            items.extend(deliveries(db, vote.waiting, Alert("market", f"Vote for week {vote.number}",
                                    f"Which market counts next? Open until {until}.", "/market", tag, left)))
    row = book.weeks.get(ctx.current.week_start)
    if row is not None and row.how and row.decided_at and now - voting.aware(row.decided_at) < timedelta(days=2):
        number = ctx.number(ctx.current)
        if row.how == "tied":
            admins = [p for p in ctx.players if p.is_admin]
            if claim(db, f"vote-tied:{ctx.season.id}:{row.week_start}"):
                items.extend(deliveries(db, admins, Alert("market", f"Week {number}: the vote is a tie",
                                        "Pick the market that counts.", "/admin/market", f"vote-{row.week_start}")))
        elif row.market and claim(db, f"vote-done:{ctx.season.id}:{row.week_start}:{row.market}"):
            items.extend(deliveries(db, ctx.roster(ctx.current), Alert("market", f"Week {number} counts {book.get(row.market).name}",
                                    "Other trades are kept, but do not score.", "/market", f"vote-{row.week_start}")))
    return items


def hush(db: Session, ctx: services.Context, vote: voting.Vote, now: datetime) -> None:
    """The clock says nothing more about this vote opening: the admin has told everyone, or chose not to."""
    claim(db, f"vote-open:{ctx.season.id}:{vote.week_start}")
    if vote.closes - LAST_CALL <= now:
        claim(db, f"vote-last:{ctx.season.id}:{vote.week_start}:{vote.closes:%d%H%M}")


def ask_to_vote(db: Session, ctx: services.Context, vote: voting.Vote, now: datetime, again: bool = False) -> int:
    """The admin sends the vote, or reminds those who have not voted. It goes out at once, whatever the hour.
    How many devices it went to."""
    hush(db, ctx, vote, now)
    kind = "message" if "market" in ctx.rules.app["alerts_off"] else "market"
    until = present.weekday_time(vote.closes, services.app_tz(), now)
    items = deliveries(db, vote.waiting, Alert(
        kind, "Your vote is missing" if again else f"Vote for week {vote.number}",
        f"Which market counts in week {vote.number}? Open until {until}.", "/market", f"vote-{vote.week_start}",
        max(60, int((vote.closes - now).total_seconds()))))
    dispatch(db, items)
    return len(items)


def clock(new_session: Callable[[], Session], now: Callable[[], datetime],
          sleep: Callable[[float], None] = time.sleep) -> None:
    while True:
        sleep(CLOCK_SECONDS)
        try:
            with new_session() as db:
                dispatch(db, due(db, now()))
        except Exception:  # the clock must keep going; the next tick tries again
            log.exception("alert clock tick failed")


def start(environ: Mapping[str, str] = os.environ) -> Optional[threading.Thread]:
    """On Render only, like the keep-awake (app/awake.py): a laptop or a test never sends alerts by itself."""
    if not environ.get("RENDER_EXTERNAL_URL", "").startswith("https://") or environ.get("PUSH_CLOCK", "") == "0":
        return None
    from .db import new_session
    thread = threading.Thread(target=clock, args=(new_session, lambda: datetime.now(timezone.utc)),
                              name="push-clock", daemon=True)
    thread.start()
    log.info("alert clock started: every %d minutes", CLOCK_SECONDS // 60)
    return thread
