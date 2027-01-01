"""AI deep breakdown: strategy, risks and a read on individual trips.

Pure Python apart from the one client call. Every number the model sees comes
from analysis.py, rounded here; the model describes those numbers and computes
nothing. Its answer is schema-bound JSON, checked and trimmed before anything
is stored or shown.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from . import analysis

VERDICTS = ("working", "mixed", "not working", "not enough data")
GRADES = ("good", "fair", "poor")
MAX_TRIPS_SHOWN = 24  # per player, so a busy week stays one cheap call
MAX_TEXT = 700  # characters per field kept from the answer
MAX_ITEMS = 4  # strengths / risks per player
MAX_GRADED = 12  # trip reads per player

INSTRUCTION = """You are the analyst for a private paper-trading competition between friends.
The JSON below describes each player's closed round trips ("trips": one position from
flat to flat) and figures computed from them. Every number has already been computed.
Do not calculate anything, do not estimate, and quote numbers exactly as they appear.

For each player in "players", return:
- strategy: 2 to 3 sentences on how this player traded: pace (see "style"), instruments,
  direction, position size against the account, whether stops show up, how they exited.
  Describe, do not judge.
- verdict: is this way of trading working on these numbers? One of "working", "mixed",
  "not working", "not enough data". Use "not enough data" when summary.closed_trips is
  under 3. Under 10 trips, prefer "mixed" unless the figures are one-sided.
- verdict_reason: one sentence tied to the figures that decided the verdict.
- strengths: up to 3 short points, each tied to a figure (profit_factor, payoff,
  losses kept small, holding winners longer, stops in place, small planned risk, ...).
  Empty if none.
- risks: up to 3 short points about risk, each tied to a figure: largest loss against the
  account, planned risk per trip against the account, trips with no stop in the captures,
  losses past the stop, drawdown, size after losses, concentration in one symbol, leverage,
  holding losers longer, commission drag, positions left open. Use the "flags" list.
  Empty if none.
- trades: a read on the trips listed for this player, at most 8: the biggest win, the
  biggest loss and any trip with tags, then others if useful. For each, "id" exactly as
  given (for example "T3"), a grade and one sentence. Grade the decision process given
  what the player knew at the time (size against the account, how much was risked to the
  stop, whether the loss stayed within it, how long it was held, whether it came straight
  after a loss), not only the result:
  "good" = sized and managed well whatever the outcome; "fair" = acceptable with one flaw;
  "poor" = oversized, a loss allowed to grow, revenge-style re-entry, or similar.
- focus: one habit to watch next time, about process (sizing, exits, pacing), in one
  sentence.

Risk figures: a trip's "stop" is the first stop level the captures show for it, and
"planned_risk" is what hitting it would have cost: |entry - stop| x qty. "risk_pct_of_account"
is that as a share of the account, "r_multiple" is net / planned_risk (-1 means the loss was
exactly the planned risk; below -1 the exit came beyond the stop), and "planned_reward_to_risk"
compares the first take-profit with the stop. A null stop means no stop appears in the
captures; that does not prove none was used, so say "no stop in the captures".

Also return "comparison": 2 to 3 sentences on how the players' approaches differed in this
period and which figures explain the result. With one player, describe that player's period.

Strict rules:
- Give no investment advice. Never suggest buying, selling, holding or avoiding any
  symbol or instrument, and never predict prices or markets.
- Comment only on what the figures show. If a figure is missing or the sample is small,
  say "not enough data" instead of guessing.
- If a player is marked "reconciled": false, say once that their figures may be incomplete.
- Plain words, no emoji, no markdown, no headings inside the strings.

JSON:
"""


def response_schema() -> dict:
    trade = {
        "type": "OBJECT",
        "properties": {
            "id": {"type": "STRING"},
            "grade": {"type": "STRING", "enum": list(GRADES)},
            "note": {"type": "STRING"},
        },
        "required": ["id", "grade", "note"],
    }
    player = {
        "type": "OBJECT",
        "properties": {
            "name": {"type": "STRING"},
            "strategy": {"type": "STRING"},
            "verdict": {"type": "STRING", "enum": list(VERDICTS)},
            "verdict_reason": {"type": "STRING"},
            "strengths": {"type": "ARRAY", "items": {"type": "STRING"}},
            "risks": {"type": "ARRAY", "items": {"type": "STRING"}},
            "trades": {"type": "ARRAY", "items": trade},
            "focus": {"type": "STRING"},
        },
        "required": ["name", "strategy", "verdict", "verdict_reason", "strengths", "risks", "trades", "focus"],
    }
    return {
        "type": "OBJECT",
        "properties": {
            "comparison": {"type": "STRING"},
            "players": {"type": "ARRAY", "items": player},
        },
        "required": ["comparison", "players"],
    }


# ---------------------------------------------------------------------------
# What the model is shown
# ---------------------------------------------------------------------------

def _r(value: Optional[Decimal], places: str = "0.01") -> Optional[str]:
    return None if value is None else str(Decimal(value).quantize(Decimal(places)))


def _when(value: Optional[datetime]) -> Optional[str]:
    return None if value is None else f"{value:%a %H:%M}"


def trip_id(trip: analysis.Trip) -> str:
    return f"T{trip.number}"


def chosen_trips(b: analysis.Breakdown) -> list[analysis.Trip]:
    """All trips when they fit; otherwise the biggest results and every tagged trip."""
    if len(b.trips) <= MAX_TRIPS_SHOWN:
        return list(b.trips)
    routine = {"carried", "scaled_in", "scaled_out", "quick", "no_stop"}  # common; counted in the summary
    notable = {t.number for t in b.trips if set(t.tags) - routine}
    by_size = sorted(b.trips, key=lambda t: abs(t.net), reverse=True)
    keep = set(list(notable)[: MAX_TRIPS_SHOWN // 2])
    for trip in by_size:
        if len(keep) >= MAX_TRIPS_SHOWN:
            break
        keep.add(trip.number)
    return [t for t in b.trips if t.number in keep]


def player_payload(name: str, b: analysis.Breakdown, return_pct: Optional[Decimal] = None) -> dict[str, Any]:
    shown = chosen_trips(b)

    def side(s: analysis.SideSummary) -> dict:
        return {"trips": s.trips, "wins": s.wins, "net": _r(s.net)}

    return {
        "name": name,
        "account_at_start": _r(b.equity_base),
        "return_pct": _r(return_pct),
        "reconciled": b.reconciled is not False,
        "style": b.style or None,
        "summary": {
            "closed_trips": b.count,
            "fills": b.fill_count,
            "wins": b.wins,
            "losses": b.losses,
            "win_rate_pct": _r(b.win_rate),
            "net": _r(b.net),
            "profit_factor": _r(b.profit_factor),
            "expectancy_per_trip": _r(b.expectancy),
            "avg_win": _r(b.avg_win),
            "avg_loss": _r(b.avg_loss),
            "payoff": _r(b.payoff),
            "max_drawdown": _r(b.max_drawdown),
            "max_drawdown_pct": _r(b.max_drawdown_pct),
            "longest_win_streak": b.win_streak,
            "longest_loss_streak": b.loss_streak,
            "median_hold": analysis.describe_hold(b.hold_median),
            "median_hold_wins": analysis.describe_hold(b.hold_win),
            "median_hold_losses": analysis.describe_hold(b.hold_loss),
            "median_size_pct_of_account": _r(b.size_median_pct),
            "max_size_pct_of_account": _r(b.size_max_pct),
            "commission": _r(b.commission),
            "commission_pct_of_gross_profit": _r(b.commission_share),
            "long": side(b.long),
            "short": side(b.short),
            "trips_with_stop": b.with_stop,
            "trips_without_stop_in_captures": b.without_stop,
            "avg_risk_pct_of_account": _r(b.risk_avg_pct),
            "max_risk_pct_of_account": _r(b.riskiest.risk_pct) if b.riskiest else None,
            "avg_r_multiple": _r(b.r_avg),
            "trips_with_stop_and_target": b.with_target,
            "avg_planned_reward_to_risk": _r(b.planned_rr_avg),
        },
        "by_symbol": [
            {"symbol": r.symbol, "trips": r.trips, "wins": r.wins, "net": _r(r.net)} for r in b.by_symbol[:8]
        ],
        # in the words of the instruction above, which breakdowns already written were hashed with too
        "flags": [f.text.replace("the pictures", "the captures") for f in b.flags],
        "open_positions": [
            {"symbol": t.symbol, "side": t.side, "qty": _r(t.size, "0.0001"), "entry": _r(t.entry_price, "0.0001")}
            for t in b.open_trips
        ],
        "trips_listed": f"{len(shown)} of {b.count}",
        "trips": [
            {
                "id": trip_id(t),
                "symbol": t.symbol,
                "side": t.side,
                "qty": _r(t.peak, "0.0001"),
                "entry": _r(t.entry_price, "0.0001"),
                "exit": _r(t.exit_price, "0.0001"),
                "opened": None if t.open_unknown else _when(t.opened_at),
                "closed": _when(t.closed_at),
                "held": analysis.describe_hold(t.held),
                "net": _r(t.net),
                "pct_of_account": _r(t.account_pct),
                "size_pct_of_account": _r(t.size_pct),
                "price_move_pct": _r(t.move_pct),
                "exit_order": t.exit_type,
                "stop": _r(t.stop, "0.0001"),
                "stop_from": t.stop_label,
                "target": _r(t.target, "0.0001"),
                "planned_risk": _r(t.risk),
                "risk_pct_of_account": _r(t.risk_pct),
                "r_multiple": _r(t.r_multiple),
                "planned_reward_to_risk": _r(t.planned_rr),
                "tags": t.tag_labels,
            }
            for t in shown
        ],
    }


def build_payload(period: str, players: list[dict[str, Any]]) -> dict[str, Any]:
    return {"period": period, "players": players}


def payload_hash(payload: dict[str, Any]) -> str:
    """Changes whenever any figure the model was shown changes."""
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_prompt(payload: dict[str, Any]) -> str:
    return INSTRUCTION + json.dumps(payload, separators=(",", ":"), default=str)


# ---------------------------------------------------------------------------
# What is kept from the answer
# ---------------------------------------------------------------------------

class BadInsight(ValueError):
    pass


def _text(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1].rstrip() + "…"


def clean(answer: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Keep only well-formed parts that refer to players and trips that exist."""
    known = {p["name"]: {t["id"] for t in p["trips"]} for p in payload["players"]}
    players = []
    seen = set()
    for item in answer.get("players") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if name not in known or name in seen:
            continue
        seen.add(name)
        verdict = item.get("verdict") if item.get("verdict") in VERDICTS else "not enough data"
        trades = []
        for trade in item.get("trades") or []:
            if not isinstance(trade, dict):
                continue
            tid = str(trade.get("id") or "").strip().upper()
            if tid in known[name] and trade.get("grade") in GRADES and tid not in {t["id"] for t in trades}:
                trades.append({"id": tid, "grade": trade["grade"], "note": _text(trade.get("note"))})
        players.append({
            "name": name,
            "strategy": _text(item.get("strategy")),
            "verdict": verdict,
            "verdict_reason": _text(item.get("verdict_reason")),
            "strengths": [_text(s) for s in (item.get("strengths") or []) if str(s or "").strip()][:MAX_ITEMS],
            "risks": [_text(s) for s in (item.get("risks") or []) if str(s or "").strip()][:MAX_ITEMS],
            "trades": sorted(trades, key=lambda t: int(t["id"][1:]))[:MAX_GRADED],
            "focus": _text(item.get("focus")),
        })
    if not players:
        raise BadInsight("The model's answer did not mention any player.")
    order = list(known)
    players.sort(key=lambda p: order.index(p["name"]))
    return {"comparison": _text(answer.get("comparison")), "players": players}


CALL_TIMEOUT = 300.0  # seconds; a busy model has taken three minutes to answer this


def generate(client: Any, payload: dict[str, Any], patient: bool = True) -> dict[str, Any]:
    """One schema-bound text call. Raises gemini.GeminiError or BadInsight."""
    answer = client.structured(build_prompt(payload), response_schema(), patient=patient, timeout=CALL_TIMEOUT)
    return clean(answer, payload)
