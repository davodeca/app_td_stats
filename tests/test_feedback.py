"""Feedback: what is accepted, the AI's read, and the email. No network, no database."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from app import feedback
from app.config import get_settings
from app.gemini import GeminiError
from app.models import Feedback

ADDRESS = "someone@example.test"


def settings(**changes):
    base = replace(get_settings(), resend_api_key="re_test", feedback_email_to=ADDRESS,
                   feedback_email_from="TradeBattle <onboarding@resend.dev>")
    return replace(base, **changes)


def entry(**changes) -> Feedback:
    values = dict(id=5, player_id=2, kind="bug", text="The confirm page\nskips a row.", page="/submit/3/confirm",
                  ai_state="pending", ai_reply="", ai_understanding="", ai_thinking="", ai_area="", ai_priority="",
                  ai_model="", ai_error="", emailed_at=None, email_error="", handled_at=None,
                  created_at=datetime.now(timezone.utc))
    values.update(changes)
    row = Feedback(**{k: v for k, v in values.items()})
    row.player = SimpleNamespace(name="Sam")
    return row


class FakeDb:
    def __init__(self, row):
        self.row, self.commits = row, 0

    def get(self, model, key):
        return self.row if key == self.row.id else None

    def commit(self):
        self.commits += 1


class Reader:
    def __init__(self, answer=None, error=None, provider="gemini", model="reader-model"):
        self.answer, self.error, self.provider, self.model, self.prompts = answer, error, provider, model, []

    def structured(self, prompt, schema, patient=False, timeout=None):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.answer


GOOD = {"reply": "Thanks, Sam. Confirm the row by hand for now.", "understanding": "A row goes missing.",
        "thinking": "Likely the overlap between two captures. Check the dedupe on the confirm page.",
        "area": "Confirm page", "priority": "HIGH"}


def test_feedback_is_cleaned_and_limited():
    assert feedback.clean("idea", "  more charts  ", "/week/2026-12-07") == ("idea", "more charts", "/week/2026-12-07")
    assert feedback.clean("idea", "x", "https://elsewhere.example")[2] == ""  # only a path of this app is kept
    with pytest.raises(feedback.FeedbackProblem, match="Choose what kind"):
        feedback.clean("rant", "x", "")
    with pytest.raises(feedback.FeedbackProblem, match="Write what"):
        feedback.clean("bug", "   ", "")
    with pytest.raises(feedback.FeedbackProblem, match="under 2000"):
        feedback.clean("bug", "x" * 2001, "")


def test_the_first_reader_that_answers_is_used_and_the_email_carries_its_read():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.headers["authorization"], json.loads(request.content)))
        return httpx.Response(200, json={"id": "email-1"})

    row = entry()
    broken = Reader(error=GeminiError("network", "Google did not answer."))
    good = Reader(answer=GOOD, provider="groq", model="groq-model")
    counted = []
    feedback.process(FakeDb(row), 5, [(broken, True), (good, True)], settings(), "http://app/admin#feedback",
                     http=httpx.Client(transport=httpx.MockTransport(handler)), count_call=counted.append)
    assert counted == ["gemini", "groq"]
    assert row.ai_state == "done" and row.ai_model == "groq-model" and row.ai_priority == "high"
    assert row.emailed_at is not None and row.email_error == ""
    (auth, body), = sent
    assert auth == "Bearer re_test" and body["to"] == [ADDRESS]
    assert body["subject"].startswith("TradeBattle feedback from Sam: The confirm page skips a row.")
    for part in ("The confirm page\nskips a row.", "Likely the overlap", "Reply shown to Sam: Thanks, Sam.",
                 "priority high", "http://app/admin#feedback"):
        assert part in body["text"]
    assert "The feedback, exactly as written" in good.prompts[0] and "skips a row." in good.prompts[0]


def test_without_a_reader_the_feedback_is_still_emailed():
    row = entry()
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))
    feedback.process(FakeDb(row), 5, [(Reader(answer=GOOD), False)], settings(), "u", http=httpx.Client(transport=transport))
    assert row.ai_state == "failed" and "used up" in row.ai_error and row.emailed_at is not None


def test_an_email_failure_is_kept_without_the_address():
    def refuse(request):
        return httpx.Response(403, json={"message": f"You can only send testing emails to your own address ({ADDRESS})."})

    row = entry(ai_state="done", ai_reply="Thanks.", ai_thinking="Read.")
    feedback.process(FakeDb(row), 5, [], settings(), "u", http=httpx.Client(transport=httpx.MockTransport(refuse)))
    assert row.emailed_at is None and "HTTP 403" in row.email_error and ADDRESS not in row.email_error
    unset = feedback.send(settings(feedback_email_to=""), feedback.Email("s", "t"))
    assert "not set up" in unset and not feedback.can_email(settings(resend_api_key=""))


def test_an_answer_without_a_reply_is_not_used():
    with pytest.raises(GeminiError):
        feedback.ai_read(Reader(answer={**GOOD, "reply": " "}), entry())


def test_an_entry_left_pending_stops_showing_as_being_read():
    assert feedback.still_reading(entry())
    assert not feedback.still_reading(entry(created_at=datetime.now(timezone.utc) - timedelta(minutes=10)))
    assert not feedback.still_reading(entry(ai_state="done"))


def test_the_doctor_never_prints_the_address(monkeypatch):
    from app import doctor
    monkeypatch.setattr(doctor, "get_settings", lambda: settings())
    ready = doctor.check_feedback_email()
    assert ready.status == doctor.OK and ADDRESS not in ready.detail
    monkeypatch.setattr(doctor, "get_settings", lambda: settings(resend_api_key=""))
    half = doctor.check_feedback_email()
    assert half.status == doctor.WARN and "RESEND_API_KEY is not set" in half.detail and ADDRESS not in half.detail
    monkeypatch.setattr(doctor, "get_settings", lambda: settings(resend_api_key="", feedback_email_to=""))
    assert "RESEND_API_KEY and FEEDBACK_EMAIL_TO are not set" in doctor.check_feedback_email().detail
