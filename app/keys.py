"""Players' own Gemini and Groq keys: for when the server's shared readers are used up.

A key is checked with one small request that costs no generation quota, then
stored encrypted (Fernet, AES with an HMAC) under KEY_ENCRYPTION_SECRET, which
lives only in the server's environment, apart from the database. Nobody sees a
key again after saving it, not even its owner or the admin: the page only says
that one is saved. It is used only to read its owner's own captures.

No web imports: main.py's /keys routes call these.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

import httpx
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from .config import Settings
from .gemini import GeminiClient
from .groq import GroqClient
from .models import PlayerKey

PROVIDERS = {"gemini": "Gemini", "groq": "Groq"}
WHERE_TO_GET = {
    "gemini": "aistudio.google.com (Get API key)",
    "groq": "console.groq.com (API Keys)",
}
MAX_KEY_LENGTH = 200


class KeyProblem(ValueError):
    """Something the player can fix: the message says what."""


def _fernet(settings: Settings) -> Optional[Fernet]:
    secret = settings.key_encryption_secret
    if not secret:
        return None
    derived = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"tradebattle-player-keys", info=b"fernet").derive(
        secret.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(derived))


def can_store(settings: Settings) -> bool:
    return _fernet(settings) is not None


def encrypt(settings: Settings, key: str) -> str:
    fernet = _fernet(settings)
    if fernet is None:
        raise KeyProblem("The server cannot store keys yet: KEY_ENCRYPTION_SECRET is not set.")
    return fernet.encrypt(key.encode("utf-8")).decode("ascii")


def decrypt(settings: Settings, secret: str) -> Optional[str]:
    """The key, or None when it cannot be read (KEY_ENCRYPTION_SECRET was changed)."""
    fernet = _fernet(settings)
    if fernet is None:
        return None
    try:
        return fernet.decrypt(secret.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


def clean(provider: str, raw: str) -> str:
    if provider not in PROVIDERS:
        raise KeyProblem("Choose Gemini or Groq.")
    key = raw.strip()
    if not key:
        raise KeyProblem(f"Paste your {PROVIDERS[provider]} key.")
    if len(key) > MAX_KEY_LENGTH or any(c.isspace() for c in key) or not key.isascii():
        raise KeyProblem(f"That does not look like a {PROVIDERS[provider]} key. Copy it again from {WHERE_TO_GET[provider]}.")
    return key


def client(provider: str, key: str, settings: Settings, http: Optional[httpx.Client] = None):
    if provider == "gemini":
        return GeminiClient(key, settings.gemini_model, http=http)
    return GroqClient(key, settings.groq_model, http=http)


def server_model(provider: str, settings: Settings) -> str:
    return settings.gemini_model if provider == "gemini" else settings.groq_model


def check(provider: str, key: str, settings: Settings, http: Optional[httpx.Client] = None) -> None:
    """One small request that costs no generation quota. Raises KeyProblem when the key will not do."""
    name = PROVIDERS[provider]
    if not server_model(provider, settings):
        raise KeyProblem(f"The server has no {name} model set yet ({provider.upper()}_MODEL), so a {name} key "
                         "cannot be used. Tell whoever runs the battle.")
    ok, message = client(provider, key, settings, http).check_model()
    if ok:
        return
    lowered = message.lower()
    if "rejected" in lowered:
        raise KeyProblem(f"{name} did not accept this key. Copy it again from {WHERE_TO_GET[provider]}.")
    if "could not reach" in lowered or "answered http" in lowered:
        raise KeyProblem(f"The key could not be checked right now ({message}) Try again in a minute.")
    raise KeyProblem(f"{name} accepted the key but not the server's model: {message} Tell whoever runs the battle.")


def saved(db: Session, player_id: int) -> dict[str, PlayerKey]:
    return {row.provider: row for row in db.scalars(select(PlayerKey).where(PlayerKey.player_id == player_id))}


def save(db: Session, player_id: int, provider: str, raw: str, settings: Settings,
         checker: Callable[[str, str, Settings], None] = check) -> None:
    """Check, encrypt and store a key, replacing the player's earlier one for that reader."""
    key = clean(provider, raw)
    if not can_store(settings):
        raise KeyProblem("The server cannot store keys yet: KEY_ENCRYPTION_SECRET is not set. Tell whoever runs the battle.")
    checker(provider, key, settings)
    row = saved(db, player_id).get(provider) or PlayerKey(player_id=player_id, provider=provider)
    row.secret = encrypt(settings, key)
    row.created_at = datetime.now(timezone.utc)
    row.last_used_at, row.last_error = None, ""
    db.add(row)
    db.commit()


def remove(db: Session, player_id: int, provider: str) -> None:
    db.execute(delete(PlayerKey).where(PlayerKey.player_id == player_id, PlayerKey.provider == provider))
    db.commit()


@dataclass
class OwnKey:
    provider: str
    key: str
    row_id: int


def usable(db: Session, player_id: int, settings: Settings) -> list[OwnKey]:
    """The player's keys that can be decrypted and have a model to call. A key that cannot be
    decrypted is marked, so the keys page can ask for it again."""
    out = []
    for provider, row in sorted(saved(db, player_id).items()):
        key = decrypt(settings, row.secret)
        if key is None:
            if can_store(settings):
                row.last_error = "This key can no longer be read on the server. Save it again."
                db.commit()
            continue
        if server_model(provider, settings):
            out.append(OwnKey(provider, key, row.id))
    return out


def note_use(db: Session, row_id: int, error: str = "") -> None:
    row = db.get(PlayerKey, row_id)
    if row is None:
        return
    row.last_used_at = datetime.now(timezone.utc)
    row.last_error = error[:300]
    db.commit()
