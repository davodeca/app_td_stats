"""The home-screen widgets: their read-only key, what they read, and the Android app's site link.

A widget runs outside the browser, so it cannot use the sign-in cookie. Instead it gets a
widget key: with one tap from the Android app (connect_link, at the end of this file), made on
the Widget page and pasted into the widget once, or written into the iPhone widget's script
(ios_script: the free Scriptable app draws it; no Mac or App Store account needed). The key opens GET /widget.json and nothing else: this week's scores, never an upload, a
confirmation or a setting. With the scores it carries what the phone's Desk, Markets and Fills
widgets show of the player's own: the days sent, a few figures without money, the last orders, and
when the exchanges open and close. Like a sign-in token, only its SHA-256 is stored; it is
shown once, when it is made. One key per player: a new key replaces the old one.
A new passcode or leaving the battle removes it (auth.sign_out_everywhere).

The Android app itself lives in android/ (android/README.md says how to build it).
"""
from __future__ import annotations

import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import auth, present
from .models import Player, WidgetKey

PREFIX = "tbw_"  # recognisable in a paste, and never mistaken for a passcode
MAX_LENGTH = 100
TOUCH_AFTER = timedelta(hours=1)  # last_used_at is written at most this often

# Wrong keys from one address: a few dozen, then a wait. The widget itself asks about
# every half hour, so only a guesser ever reaches this.
throttle = auth.Throttle(limit=20, window=15 * 60)

# The colours the widget draws each player in: the dark palette's identity colours in
# static/app.css (tests/test_widget.py checks they match).
PLAYER_HEX = {"p1": "#E6BB76", "p2": "#81C5E8", "p3": "#EFA683", "p4": "#C4D68C"}

# The Android app (android/). Chrome shows the site without an address bar only when the
# site lists the app's package and the SHA-256 of the certificate it was signed with. The
# fingerprint is public (anyone can read it from the APK); the key itself never enters the
# repo (android/README.md says where it lives).
ANDROID_PACKAGE = "com.tradebattle.app"
ANDROID_CERT_SHA256 = [
    "A8:0E:63:1C:7E:4B:31:A5:E2:32:47:ED:FB:24:CA:0D:DE:3B:4F:13:0B:1D:0A:FE:8D:51:50:28:EF:87:F5:10",
]


# The iPhone widget: a script for Scriptable (scriptable.app), shown once with its key in it.
IOS_SCRIPT = Path(__file__).with_name("ios_widget.js")
SCRIPTABLE_URL = "https://apps.apple.com/app/scriptable/id1405459188"
_SITE = re.compile(r"https?://[A-Za-z0-9.:\[\]-]+(/[A-Za-z0-9._~/-]*)?/")
_TOKEN = re.compile(re.escape(PREFIX) + r"[A-Za-z0-9_-]{20,96}")


def on_iphone(user_agent: str) -> bool:
    return "iPhone" in user_agent or "iPad" in user_agent


def ios_script(site: str, token: str) -> str:
    """The Scriptable script with this site's address and this key written in. Both go in as JSON
    strings and are checked first, so neither can end the string it sits in."""
    if not _SITE.fullmatch(site) or not _TOKEN.fullmatch(token):
        raise ValueError("not a site address or not a widget key")
    source = IOS_SCRIPT.read_text(encoding="utf-8")
    return source.replace('"__TB_SITE__"', json.dumps(site)).replace('"__TB_KEY__"', json.dumps(token))


def new_token() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def bearer(header: str) -> str:
    """The key from an 'Authorization: Bearer tbw_...' header, or ''."""
    scheme, _, value = header.strip().partition(" ")
    if scheme.lower() != "bearer":
        return ""
    value = value.strip()
    return value if value.startswith(PREFIX) and len(value) <= MAX_LENGTH else ""


def current(db: Session, player_id: int) -> Optional[WidgetKey]:
    return db.scalar(select(WidgetKey).where(WidgetKey.player_id == player_id))


def create(db: Session, player_id: int, now: Optional[datetime] = None) -> str:
    """Make the player's widget key, replacing any earlier one. Returns the key, shown once."""
    db.execute(delete(WidgetKey).where(WidgetKey.player_id == player_id))
    token = new_token()
    db.add(WidgetKey(player_id=player_id, token_hash=auth.token_hash(token),
                     created_at=now or datetime.now(timezone.utc)))
    db.commit()
    return token


def revoke(db: Session, player_id: int) -> bool:
    """Remove the player's widget key. True if there was one."""
    removed = db.execute(delete(WidgetKey).where(WidgetKey.player_id == player_id)).rowcount or 0
    db.commit()
    return removed > 0


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def player_for(db: Session, token: str, week_start, now: Optional[datetime] = None) -> Optional[Player]:
    """The player this widget key belongs to, while they may still sign in; else None."""
    if not token.startswith(PREFIX) or len(token) > MAX_LENGTH:
        return None
    row = db.scalar(select(WidgetKey).where(WidgetKey.token_hash == auth.token_hash(token)))
    if row is None or not auth.may_sign_in(db, row.player, week_start):
        return None
    now = now or datetime.now(timezone.utc)
    if row.last_used_at is None or now - _aware(row.last_used_at) > TOUCH_AFTER:
        row.last_used_at = now
        db.commit()
    return row.player


# ---------------------------------------------------------------------------
# What the widget reads
# ---------------------------------------------------------------------------

def _player_state(pw, accepts_submissions: bool) -> tuple[str, str]:
    """(state, the words the widget shows), the same words as the home page's scoreboard."""
    if pw.submission is not None:
        return "confirmed", present.pct(pw.ret.return_pct) if pw.ret.return_pct is not None else "Not counted"
    if pw.draft_id:
        return "uploaded", "Not confirmed"
    if getattr(pw, "partial", None) is not None:  # days saved, the week's equity still to come
        return "partial", present.plural(len(pw.trades), "trade") + " in"
    if accepts_submissions:
        return "waiting", "No return yet"
    return "none", "No result"


FILLS = 8  # as many of the last orders as the largest phone widget has lines


def _stamp(when: Optional[datetime]) -> str:
    return f"{when.day} {when:%b %H:%M}" if when else ""


def desk_part(desk) -> dict:
    """What the phone's Desk, Markets and Fills widgets add to the scores, from the same desk as the
    site's own (app/desk.py). Prices, never money made or lost: it lies open on a home screen."""
    from .desk import EXCHANGES, next_changes

    figures = desk.figures
    sessions = []
    for exchange in EXCHANGES:
        is_open, ahead = next_changes(exchange, desk.now)
        sessions.append({"key": exchange.key, "name": exchange.name, "open": is_open,
                         "changes": [moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") for moment in ahead]})
    return {
        "days": [{"day": d.day.strftime("%a"), "state": "done" if d.done else "busy" if d.busy else d.state, "label": d.label}
                 for d in desk.week_days if d.expected or d.uploads],
        "trades": figures.count if figures else 0,
        "won_pct": round(100 * figures.wins / figures.count) if figures else None,
        "fills": [{"at": _stamp(p.fill.closing_time), "side": p.fill.side or "", "qty": present.number(p.fill.qty),
                   "symbol": p.symbol, "price": present.price(p.fill.fill_price)} for p in desk.fills(count=FILLS)],
        "sessions": sessions,
    }


def payload(base: dict, detail, viewer_id: int, status: str, now: datetime, desk=None) -> dict:
    """This week as the widget shows it. Plain JSON: no money amounts, nothing to act on."""
    from . import services  # services imports the models and storage; keep this module light

    wins = {player.id: won for player, won in base["record"]}
    close = services.week_close(detail.week)
    players = []
    for pw in detail.players:
        token = present.player_token(pw.player.accent_color)
        state, text = _player_state(pw, detail.accepts_submissions)
        value = pw.ret.return_pct if pw.submission is not None else None
        players.append({
            "name": pw.player.name,
            "color": token,
            "hex": PLAYER_HEX[token],
            "state": state,
            "return_pct": float(round(value, 2)) if value is not None else None,
            "return_text": text,
            "sign": present.sign_class(value),  # pos | neg | zero | none
            "leading": bool(pw.is_winner),
            "weeks_won": wins.get(pw.player.id, 0),
            "you": pw.player.id == viewer_id,
        })
    return {
        "version": 1,
        "season": base["ctx"].season.name,
        "week": {
            "number": detail.number,
            "start": detail.week.week_start.isoformat(),
            "end": detail.week.week_end.isoformat(),
            "closes_at": close.isoformat(),
            "closed": bool(detail.is_closed),
            "market": detail.market.name if detail.market else None,  # the only one that counts; null: all do
            "left": present.countdown(close, now.astimezone(close.tzinfo)),
        },
        "players": players,
        "status": status,
        "updated_at": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        **({"desk": desk_part(desk)} if desk is not None else {}),
    }


def asset_links() -> list[dict]:
    """/.well-known/assetlinks.json: lets the Android app open this site full screen."""
    if not ANDROID_CERT_SHA256:
        return []
    return [{
        "relation": ["delegate_permission/common.handle_all_urls"],
        "target": {"namespace": "android_app", "package_name": ANDROID_PACKAGE,
                   "sha256_cert_fingerprints": list(ANDROID_CERT_SHA256)},
    }]


# ---------------------------------------------------------------------------
# One tap from the app: the key goes straight to the app on this phone
# ---------------------------------------------------------------------------
# A tap on a widget without a key opens /widget?app=<pairing word> in the app. The word is
# random, made by the app for this one hand-off. "Connect the widget on this phone" posts it
# back, and the answer is a redirect to an intent link: Chrome gives that link to the app
# with this package name and to no other app, without loading anything, so the key goes to
# no server and into no page. The app takes a key only with the word it is waiting for.
ANDROID_SCHEME = "tradebattle"  # tradebattle://widget-key, the app's hand-off (android/.../ConnectActivity.kt)
CONNECT_HOST = "widget-key"
_PAIRING_WORD = re.compile(r"[A-Za-z0-9_-]{22,64}")


def valid_pairing_word(value: str) -> bool:
    return bool(value) and _PAIRING_WORD.fullmatch(value) is not None


def connect_link(token: str, word: str, fallback: str) -> str:
    """The intent link that hands a new key to the app. If the app is not on the phone, Chrome
    opens the fallback page instead, which carries no key."""
    return (f"intent://{CONNECT_HOST}#Intent;scheme={ANDROID_SCHEME};package={ANDROID_PACKAGE};"
            f"S.key={token};S.word={word};S.browser_fallback_url={quote(fallback, safe='')};end")
