"""Files shared from a phone's share sheet: held per sign-in, on disk, for an hour."""
from __future__ import annotations

import io
import json
from pathlib import Path

from app import main as web
from app import present, shared

ROOT = Path(__file__).resolve().parent.parent


def test_held_files_keep_their_order_and_stay_with_one_sign_in():
    try:
        holding = shared.hold("a", [("one.png", "image/png", io.BytesIO(b"1" * 10)),
                                    ("../two.mp4", "video/mp4", io.BytesIO(b"2" * 20))], max_bytes=100)
        assert [f.name for f in holding.files] == ["one.png", "../two.mp4"]
        assert all(f.path.parent == holding.folder for f in holding.files)  # a name cannot leave the folder
        assert shared.read("a") == [("one.png", b"1" * 10, "image/png"), ("../two.mp4", b"2" * 20, "video/mp4")]
        assert shared.held("b") is None and shared.read("b") == []
        folder = holding.folder
        shared.hold("a", [("three.png", "image/png", io.BytesIO(b"3"))], max_bytes=100)  # a new share replaces
        assert not folder.exists() and [f.name for f in shared.held("a").files] == ["three.png"]
    finally:
        shared.drop("a")
    assert shared.held("a") is None


def test_empty_and_oversized_files_are_refused_with_a_reason():
    try:
        holding = shared.hold("c", [("big.mp4", "video/mp4", io.BytesIO(b"x" * 3 * 1024 * 1024)),
                                    ("empty.png", "image/png", io.BytesIO(b"")),
                                    ("ok.png", "image/png", io.BytesIO(b"ok"))], max_bytes=2 * 1024 * 1024)
        assert [f.name for f in holding.files] == ["ok.png"]
        assert holding.refused == ["big.mp4 is larger than 2 MB, so it was not kept.", "empty.png was empty."]
        many = [(f"{i}.png", "image/png", io.BytesIO(b"p")) for i in range(shared.MAX_FILES + 3)]
        holding = shared.hold("c", many, max_bytes=100)
        assert len(holding.files) == shared.MAX_FILES and holding.refused == [f"Only the first {shared.MAX_FILES} shared files are kept."]
    finally:
        shared.drop("c")


def test_old_holdings_are_swept(monkeypatch):
    holding = shared.hold("d", [("a.png", "image/png", io.BytesIO(b"a"))], max_bytes=100)
    later = holding.made_at + shared.HOLD_SECONDS + 1
    monkeypatch.setattr(shared.time, "monotonic", lambda: later)
    assert shared.held("d") is None and not holding.folder.exists()


def test_manifest_share_target_matches_the_route():
    manifest = json.loads((ROOT / "static" / "manifest.json").read_text(encoding="utf-8"))
    target = manifest["share_target"]
    assert (target["action"], target["method"], target["enctype"]) == ("/share", "POST", "multipart/form-data")
    assert [f["name"] for f in target["params"]["files"]] == ["files"]
    every = [*web.app.routes, *web.challenge_pages.router.routes, *web.market_pages.router.routes]
    routes = {(route.path, method) for route in every if hasattr(route, "path") for method in getattr(route, "methods", ())}
    assert ("/share", "POST") in routes and ("/install", "GET") in routes
    # Long-press shortcuts on the home-screen icon (Android): pages that only show, never change things.
    assert [shortcut["url"] for shortcut in manifest["shortcuts"]] == ["/submit", "/", "/challenges", "/market"]
    assert all((shortcut["url"], "GET") in routes and shortcut["short_name"] for shortcut in manifest["shortcuts"])
    assert "/install" in web.OPEN_PATHS


def test_file_sizes_read_naturally():
    assert present.file_size(10) == "1 KB"
    assert present.file_size(840 * 1024) == "840 KB"
    assert present.file_size(int(3.24 * 1024 * 1024)) == "3.2 MB"
