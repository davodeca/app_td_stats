"""Files shared to the app from a phone's share sheet, held until the Submit form takes them.

On Android the installed app appears in the share sheet (static/manifest.json,
share_target). The share sheet posts the files to /share; they wait here in a
temporary folder on disk, under the sign-in that shared them, for up to an hour.
The Submit form lists them and sends them along with the week and the equity.

Memory holds only the list; the bytes stay on disk until the upload reads them.
One server process (start.sh runs a single worker), so a dict is enough.
"""
from __future__ import annotations

import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Optional

HOLD_SECONDS = 60 * 60
MAX_FILES = 12


@dataclass(frozen=True)
class HeldFile:
    name: str
    content_type: str
    path: Path
    size: int


@dataclass
class Holding:
    made_at: float
    folder: Path
    files: list[HeldFile] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)  # what was not kept, and why


_lock = threading.Lock()
_holdings: dict[str, Holding] = {}


def _sweep(now: float) -> None:
    for key in [k for k, h in _holdings.items() if now - h.made_at > HOLD_SECONDS]:
        shutil.rmtree(_holdings.pop(key).folder, ignore_errors=True)


def _safe_name(name: str, index: int) -> str:
    stem = "".join(c if c.isalnum() or c in "._-" else "_" for c in Path(name).name)[-80:].lstrip(".")
    return f"{index:02d}-{stem or 'file'}"


def hold(key: str, files: list[tuple[str, str, BinaryIO]], max_bytes: int) -> Holding:
    """Keep these files for this sign-in, replacing anything shared before."""
    drop(key)
    holding = Holding(made_at=time.monotonic(), folder=Path(tempfile.mkdtemp(prefix="tradebattle-share-")))
    for index, (name, content_type, stream) in enumerate(files):
        if len(holding.files) >= MAX_FILES:
            holding.refused.append(f"Only the first {MAX_FILES} shared files are kept.")
            break
        path = holding.folder / _safe_name(name, index)
        with path.open("wb") as out:
            shutil.copyfileobj(stream, out, length=1024 * 1024)
        size = path.stat().st_size
        if size == 0:
            path.unlink(missing_ok=True)
            holding.refused.append(f"{name} was empty.")
        elif size > max_bytes:
            path.unlink(missing_ok=True)
            holding.refused.append(f"{name} is larger than {max_bytes // (1024 * 1024)} MB, so it was not kept.")
        else:
            holding.files.append(HeldFile(name, content_type, path, size))
    with _lock:
        _sweep(time.monotonic())
        _holdings[key] = holding
    return holding


def held(key: str) -> Optional[Holding]:
    with _lock:
        _sweep(time.monotonic())
        return _holdings.get(key)


def read(key: str) -> list[tuple[str, bytes, str]]:
    """(name, bytes, content type) of every held file, in the order they were shared."""
    holding = held(key)
    if holding is None:
        return []
    out = []
    for item in holding.files:
        try:
            out.append((item.name, item.path.read_bytes(), item.content_type))
        except OSError:
            continue  # swept between the check and the read: the form says so
    return out


def drop(key: str) -> None:
    with _lock:
        holding = _holdings.pop(key, None)
    if holding is not None:
        shutil.rmtree(holding.folder, ignore_errors=True)
