"""Shared helpers. No test here needs a database or a network connection."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from app import checks, extraction

FIXTURES = Path(__file__).resolve().parent / "fixtures"
WEEK_START, WEEK_END = date(2026, 11, 9), date(2026, 11, 15)


def load_pass(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def compare(stem: str, first: str = "", second: str = "") -> extraction.ImageResult:
    """Two-pass result for a fixture image, e.g. compare('history_1')."""
    return extraction.compare_passes(
        load_pass(f"{first or stem}.pass1.json"), load_pass(f"{second or stem}.pass2.json")
    )


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES


@pytest.fixture
def overlapping_rows() -> list[extraction.RowResult]:
    """Rows of the two overlapping scroll screenshots, tagged with a capture id each."""
    rows: list[extraction.RowResult] = []
    for capture_id, stem in ((1, "history_1"), (2, "history_2")):
        # Pass 1 is paired with itself: this fixture is about overlap, not about
        # the two passes disagreeing (history_1.pass2 is deliberately unsure).
        reading = load_pass(f"{stem}.pass1.json")
        result = extraction.compare_passes(reading, reading)
        for row in result.rows:
            row.capture_ids = [capture_id]
        rows.extend(result.rows)
    return rows


@pytest.fixture
def unique_rows(overlapping_rows) -> list[extraction.RowResult]:
    return checks.dedupe_rows(overlapping_rows)[0]
