"""AI weekly review: text only, from numbers computed in scoring.py.

The model is given a compact JSON of both players' stats and asked to comment
on what the numbers show. It computes nothing and gives no advice.
"""
from __future__ import annotations

import json
from typing import Any

REVIEW_INSTRUCTION = """You are writing a short review of one week of a private paper-trading competition
between friends. The JSON below holds every number you may use. All arithmetic has
already been done; do not calculate anything new and do not restate numbers that are
not in the JSON.

Write under 250 words of plain prose, no headings, no bullet points, no emoji. Cover:
1. Who won the week and by how much (difference in return_pct).
2. One thing each player did well, judged only from their numbers.
3. One thing each player should fix, judged only from their numbers.
4. One trend across the recent weeks listed in previous_return_pct.

Strict rules:
- Comment only on what the numbers show.
- Give no investment advice. Recommend no specific trades, tickers or instruments.
- Where a sample is too small to judge (few trades, few weeks, or a stat listed under
  "partial"), say "not enough data" rather than guessing.
- If a player's week is marked reconciled=false, mention that their trade statistics
  are incomplete.

JSON:
"""


def build_review_payload(week_label: str, players: list[dict[str, Any]]) -> dict[str, Any]:
    """`players` entries: name, return_pct, stats{...}, partial[...], reconciled,
    previous_return_pct[...] (up to three earlier weeks, oldest first)."""
    return {"week": week_label, "players": players}


def build_prompt(payload: dict[str, Any]) -> str:
    return REVIEW_INSTRUCTION + json.dumps(payload, separators=(",", ":"), default=str)


CALL_TIMEOUT = 300.0  # seconds; a busy model has taken minutes to answer


def generate_review(client: Any, payload: dict[str, Any], patient: bool = True) -> str:
    """One text call. Raises gemini.GeminiError; the caller keeps the page working."""
    return client.text(build_prompt(payload), patient=patient, timeout=CALL_TIMEOUT)
