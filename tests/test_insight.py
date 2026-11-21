"""The deep breakdown: what the model is shown, and what is kept from its answer."""
from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest

from app import insight
from app.gemini import GeminiClient, GeminiError
from tests.test_analysis import run, trips_from

D = Decimal


def payload_for(*results_per_player):
    players = [
        insight.player_payload(f"P{i + 1}", run(trips_from(results)), D("1.25"))
        for i, results in enumerate(results_per_player)
    ]
    return insight.build_payload("Week 1 (2026-11-09 to 2026-11-15)", players)


def test_payload_holds_rounded_figures_and_every_trip():
    payload = payload_for([300, -100, 50])
    (p,) = payload["players"]
    assert p["summary"]["closed_trips"] == 3 and p["summary"]["net"] == "250.00"
    assert p["summary"]["profit_factor"] == "3.50"
    assert [t["id"] for t in p["trips"]] == ["T1", "T2", "T3"]
    assert p["trips"][1]["tags"] == ["biggest loss"]
    assert p["trips_listed"] == "3 of 3"
    assert p["return_pct"] == "1.25" and p["reconciled"] is True
    # Plain JSON: nothing that only Python understands.
    json.dumps(payload)


def test_a_busy_week_lists_the_notable_trips_only():
    results = [10] * 40 + [-900] + [15] * 20
    payload = payload_for(results)
    trips = payload["players"][0]["trips"]
    assert len(trips) == insight.MAX_TRIPS_SHOWN
    assert any(t["net"] == "-900.00" for t in trips)
    assert payload["players"][0]["trips_listed"] == f"{insight.MAX_TRIPS_SHOWN} of 61"


def test_hash_changes_with_any_figure():
    assert insight.payload_hash(payload_for([100, -50])) == insight.payload_hash(payload_for([100, -50]))
    assert insight.payload_hash(payload_for([100, -50])) != insight.payload_hash(payload_for([100, -51]))


def test_prompt_rules_forbid_advice_and_arithmetic():
    prompt = insight.build_prompt(payload_for([100]))
    for rule in ("Give no investment advice", "Do not calculate anything", "not enough data",
                 "never predict prices", '"reconciled": false'):
        assert rule in prompt
    assert prompt.endswith(json.dumps(payload_for([100]), separators=(",", ":")))


def answer(**overrides):
    base = {
        "comparison": "  Two   different\napproaches. ",
        "players": [{
            "name": "P1", "strategy": "Swing.", "verdict": "mixed", "verdict_reason": "PF 3.50.",
            "strengths": ["Small losses.", "", None], "risks": ["One big win."],
            "trades": [
                {"id": "t2", "grade": "good", "note": "Cut quickly."},
                {"id": "T1", "grade": "fair", "note": "Fine."},
                {"id": "T9", "grade": "good", "note": "Invented."},
                {"id": "T1", "grade": "poor", "note": "Duplicate."},
                {"id": "T3", "grade": "excellent", "note": "Not a grade."},
            ],
            "focus": "Keep it up.",
        }],
    }
    base.update(overrides)
    return base


def test_clean_keeps_only_known_players_trips_and_grades():
    data = insight.clean(answer(), payload_for([300, -100, 50]))
    assert data["comparison"] == "Two different approaches."
    (p,) = data["players"]
    assert [(t["id"], t["grade"]) for t in p["trades"]] == [("T1", "fair"), ("T2", "good")]
    assert p["strengths"] == ["Small losses."]


def test_clean_drops_invented_players_and_orders_by_seed():
    payload = payload_for([100, -50, 30], [20])
    reply = answer(players=[
        {**answer()["players"][0], "name": "P2", "trades": []},
        {**answer()["players"][0], "name": "Somebody"},
        {**answer()["players"][0], "verdict": "brilliant"},
    ])
    data = insight.clean(reply, payload)
    assert [p["name"] for p in data["players"]] == ["P1", "P2"]
    assert data["players"][0]["verdict"] == "not enough data"  # an unknown verdict is not passed on


def test_clean_refuses_an_answer_about_nobody():
    with pytest.raises(insight.BadInsight):
        insight.clean({"comparison": "x", "players": [{"name": "Ghost"}]}, payload_for([100]))


def test_long_text_is_cut():
    data = insight.clean(answer(comparison="word " * 400), payload_for([100]))
    assert len(data["comparison"]) == insight.MAX_TEXT and data["comparison"].endswith("…")


def client_answering(status=200, body=None, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx.Response(status, json=body if body is not None else {})
    return GeminiClient("key", "flash", http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_generate_sends_one_schema_bound_call():
    seen = []
    reply = {"candidates": [{"content": {"parts": [{"text": json.dumps(answer())}]}}]}
    data = insight.generate(client_answering(body=reply, seen=seen), payload_for([300, -100, 50]))
    assert data["players"][0]["name"] == "P1"
    (body,) = seen
    config = body["generationConfig"]
    assert config["responseMimeType"] == "application/json"
    assert config["responseSchema"] == insight.response_schema()
    assert "inline_data" not in body["contents"][0]["parts"][0]


def test_a_busy_model_is_retried_in_the_background_job():
    client = client_answering(status=503)
    waits = []
    client._sleep = waits.append
    with pytest.raises(GeminiError) as caught:
        insight.generate(client, payload_for([100]))
    assert caught.value.kind == "network" and len(waits) == 2  # two retries, then the page is told
    with pytest.raises(GeminiError):
        insight.generate(client_answering(status=503), payload_for([100]), patient=False)


def test_generate_rejects_text_that_is_not_json():
    reply = {"candidates": [{"content": {"parts": [{"text": "Here is my analysis"}]}}]}
    with pytest.raises(GeminiError) as caught:
        insight.generate(client_answering(body=reply), payload_for([100]))
    assert caught.value.kind == "bad_response"


def test_thinking_is_kept_low_and_dropped_for_a_model_that_refuses_it():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body["generationConfig"].get("thinkingConfig"))
        if body["generationConfig"].get("thinkingConfig"):
            return httpx.Response(400, json={"error": {"message": "Thinking level is not supported for this model."}})
        reply = json.dumps(answer())
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": reply}]}}]})

    client = GeminiClient("key", "flash", http=httpx.Client(transport=httpx.MockTransport(handler)))
    data = insight.generate(client, payload_for([300, -100, 50]))
    assert data["players"][0]["name"] == "P1"
    assert seen == [{"thinkingLevel": "low"}, None]


def test_the_call_may_wait_longer_than_a_page_request():
    timeouts = []

    class Recorder(httpx.Client):
        def post(self, url, **kw):
            timeouts.append(kw.get("timeout"))
            return super().post(url, **kw)

    reply = {"candidates": [{"content": {"parts": [{"text": json.dumps(answer())}]}}]}
    client = GeminiClient("key", "flash", http=Recorder(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=reply))))
    insight.generate(client, payload_for([100]))
    assert timeouts == [insight.CALL_TIMEOUT]


def test_a_failed_attempt_is_shown_only_while_it_is_the_latest_news():
    from datetime import datetime, timedelta, timezone

    from app import jobs

    key = ("test", "week")
    jobs.note_problem(key, "Google is busy.")
    assert jobs.last_problem(key) == "Google is busy."
    later = datetime.now(timezone.utc) + timedelta(seconds=5)
    assert jobs.last_problem(key, newer_than=later) == ""  # a breakdown stored after it wins
    assert jobs.last_problem(key, within=-1) == ""  # old news
    jobs._problems.pop(key)


def test_a_breakdown_job_reports_its_problem_and_frees_the_slot():
    import time as clock

    from app import jobs

    key = ("job", "season")
    assert jobs.start_writing(key, lambda: (clock.sleep(0.2), "The model was busy.")[1])
    assert jobs.start_writing(key, lambda: "") is False  # one at a time
    assert jobs.writing_since(key) is not None
    deadline = clock.monotonic() + 5
    while jobs.writing_since(key) is not None and clock.monotonic() < deadline:
        clock.sleep(0.02)
    assert jobs.writing_since(key) is None
    assert jobs.last_problem(key) == "The model was busy."
    jobs._problems.pop(key)


def test_payload_carries_the_planned_risk_of_each_trip():
    from tests.test_analysis import fill, levels

    fills = [levels(fill("AAPL", "buy", "100", "100", 0), stop_loss="98", take_profit="106"),
             fill("AAPL", "sell", "100", "104", 60), fill("MSFT", "buy", "10", "50", 90), fill("MSFT", "sell", "10", "49", 120)]
    p = insight.player_payload("P1", run(fills))
    aapl, msft = p["trips"]
    assert (aapl["stop"], aapl["target"], aapl["stop_from"]) == ("98.0000", "106.0000", "stop loss on the opening order")
    assert (aapl["planned_risk"], aapl["risk_pct_of_account"], aapl["r_multiple"]) == ("200.00", "0.20", "2.00")
    assert aapl["planned_reward_to_risk"] == "3.00"
    assert msft["stop"] is None and msft["r_multiple"] is None and "no stop seen" in msft["tags"]
    summary = p["summary"]
    assert (summary["trips_with_stop"], summary["trips_without_stop_in_captures"]) == (1, 1)
    assert summary["max_risk_pct_of_account"] == "0.20" and summary["avg_r_multiple"] is None
    prompt = insight.build_prompt(insight.build_payload("Week 1", [p]))
    assert "no stop in the captures" in prompt and "r_multiple" in prompt
