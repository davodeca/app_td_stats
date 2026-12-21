"""Thin Gemini REST client. Server-side only; the key never reaches a browser.

The key travels in a request header, never in a URL, so it cannot end up in an
access log or an error message. Call counting for the daily budget is done by
the caller (services.py), which knows the database.
"""
from __future__ import annotations

import base64
import json
import re
import time
from typing import Callable, Optional

import httpx

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
MAX_RATE_LIMIT_WAITS = 3  # per call, when being patient
MAX_WAIT_SECONDS = 65.0  # a per-minute limit clears within a minute
NETWORK_BACKOFF = (4.0, 10.0)  # seconds before the first and second retry of a 5xx / dropped connection


class GeminiError(Exception):
    """kind: not_configured | rate_limited | quota_exhausted | network | bad_response | model_not_found"""

    def __init__(self, kind: str, message: str, retry_after: Optional[float] = None):
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after


def _seconds(text: object) -> Optional[float]:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)s\s*", str(text or ""))
    return float(match.group(1)) if match else None


def classify_429(payload: dict) -> GeminiError:
    """Tell a per-minute limit (worth waiting for) from the daily quota (not worth it).

    Google's 429 carries a QuotaFailure naming the quota that was hit, and
    usually a RetryInfo with how long to wait.
    """
    details = (payload.get("error") or {}).get("details") or []
    quota_ids = [
        str(violation.get("quotaId", ""))
        for detail in details if str(detail.get("@type", "")).endswith("QuotaFailure")
        for violation in detail.get("violations") or []
    ]
    if any("PerDay" in quota_id for quota_id in quota_ids):
        return GeminiError(
            "quota_exhausted",
            "The Gemini daily quota for this key is used up. It resets at midnight Pacific time.",
        )
    delay = next(
        (_seconds(d.get("retryDelay")) for d in details if str(d.get("@type", "")).endswith("RetryInfo")), None
    )
    return GeminiError("rate_limited", "The Gemini per-minute rate limit was reached.", retry_after=delay)


class GeminiClient:
    provider = "gemini"

    def __init__(
        self, api_key: str, model: str, http: Optional[httpx.Client] = None, timeout: float = 120.0,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.api_key = api_key
        self.model = model
        self._http = http or httpx.Client(timeout=timeout)
        self._sleep = sleep
        # Called with (seconds, reason) just before the client waits, so a
        # background job can tell the player why nothing seems to be happening.
        self.on_wait: Optional[Callable[[float, str], None]] = None

    @property
    def ready(self) -> bool:
        """Both the key and the model name are configured."""
        return bool(self.api_key and self.model)

    def _require_ready(self) -> None:
        if not self.ready:
            missing = "GEMINI_API_KEY" if not self.api_key else "GEMINI_MODEL"
            raise GeminiError("not_configured", f"{missing} is not set on the server.")

    def _post_once(self, body: dict, timeout: Optional[float] = None) -> str:
        url = f"{API_ROOT}/models/{self.model}:generateContent"
        extra = {"timeout": timeout} if timeout else {}
        try:
            response = self._http.post(url, json=body, headers={"x-goog-api-key": self.api_key}, **extra)
        except httpx.HTTPError as exc:
            raise GeminiError("network", f"Could not reach the Gemini API ({type(exc).__name__}).") from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code == 429:
            raise classify_429(payload if isinstance(payload, dict) else {})
        if response.status_code >= 500:
            raise GeminiError("network", f"The Gemini API is unavailable (HTTP {response.status_code}).")
        if response.status_code >= 400:
            detail = str((payload.get("error") or {}).get("message", ""))[:300] if isinstance(payload, dict) else ""
            if response.status_code == 404:
                raise GeminiError(
                    "model_not_found",
                    f"Gemini does not know the model '{self.model}'. Set GEMINI_MODEL to a current Flash model id.",
                )
            if response.status_code in (401, 403) or "api key" in detail.lower():
                raise GeminiError("not_configured", "Gemini rejected the API key.")  # not about the picture
            raise GeminiError(
                "bad_response", f"Gemini rejected the request (HTTP {response.status_code}). {detail}".strip()
            )
        try:
            parts = payload["candidates"][0]["content"]["parts"]
            text = "".join(part.get("text", "") for part in parts)
        except (KeyError, IndexError, TypeError) as exc:
            raise GeminiError("bad_response", "Gemini returned no usable content.") from exc
        if not text.strip():
            raise GeminiError("bad_response", "Gemini returned an empty answer.")
        return text

    def _generate(self, body: dict, patient: bool, timeout: Optional[float] = None) -> str:
        """One logical call. A patient call waits out per-minute limits and brief outages;
        an impatient one (inside a web request) fails straight away."""
        self._require_ready()
        rate_waits = network_tries = 0
        while True:
            try:
                return self._post_once(body, timeout)
            except GeminiError as exc:
                if not patient:
                    raise
                if exc.kind == "rate_limited" and rate_waits < MAX_RATE_LIMIT_WAITS:
                    rate_waits += 1
                    wait = min((exc.retry_after or 20.0) + 1.0, MAX_WAIT_SECONDS)
                    reason = "the model's per-minute limit"
                elif exc.kind == "network" and network_tries < len(NETWORK_BACKOFF):
                    wait = NETWORK_BACKOFF[network_tries]
                    network_tries += 1
                    reason = "the model to become reachable again"
                else:
                    raise
                if self.on_wait:
                    self.on_wait(wait, reason)
                self._sleep(wait)

    def extract(
        self, image_bytes: bytes, mime_type: str, instruction: str, schema: dict, patient: bool = True,
    ) -> dict:
        """One schema-bound vision call at temperature 0. Returns the parsed JSON object."""
        body = {
            "contents": [{
                "role": "user",
                "parts": [
                    {"inline_data": {"mime_type": mime_type, "data": base64.b64encode(image_bytes).decode("ascii")}},
                    {"text": instruction},
                ],
            }],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                "responseSchema": schema,
            },
        }
        text = self._generate(body, patient)
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise GeminiError("bad_response", "Gemini did not return valid JSON for the schema.") from exc
        if not isinstance(data, dict):
            raise GeminiError("bad_response", "Gemini returned JSON that is not an object.")
        return data

    def text(self, prompt: str, patient: bool = False, timeout: Optional[float] = None) -> str:
        """One text-only call (the weekly review). It runs in a background job, so it may be
        patient and may wait longer than a page request could."""
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.4},
        }
        return self._generate(body, patient, timeout).strip()

    def structured(
        self, prompt: str, schema: dict, patient: bool = False, timeout: Optional[float] = None,
    ) -> dict:
        """One schema-bound text call (the deep breakdown). It runs in a background job, so it
        may be patient and may wait longer than a page request could.

        Thinking is asked to stay low: the figures are already computed, and a long think
        only makes the answer slower. A model that does not take the setting is asked again
        without it."""
        config = {
            "temperature": 0.3,
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "thinkingConfig": {"thinkingLevel": "low"},
        }
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": config}
        try:
            text = self._generate(body, patient, timeout)
        except GeminiError as exc:
            if exc.kind != "bad_response" or "think" not in str(exc).lower():
                raise
            del config["thinkingConfig"]
            text = self._generate(body, patient, timeout)
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise GeminiError("bad_response", "Gemini did not return valid JSON for the schema.") from exc
        if not isinstance(data, dict):
            raise GeminiError("bad_response", "Gemini returned JSON that is not an object.")
        return data

    def check_model(self) -> tuple[bool, str]:
        """Ask Google whether the key works and the model exists. Uses no generation quota.

        Returns (ok, what to tell the person setting this up).
        """
        if not self.api_key:
            return False, "GEMINI_API_KEY is not set."
        if not self.model:
            return False, "GEMINI_MODEL is not set. " + self._flash_models()
        headers = {"x-goog-api-key": self.api_key}
        try:
            response = self._http.get(f"{API_ROOT}/models/{self.model}", headers=headers, timeout=20)
        except httpx.HTTPError as exc:
            return False, f"Could not reach the Gemini API ({type(exc).__name__})."
        if response.status_code == 200:
            try:
                methods = response.json().get("supportedGenerationMethods") or []
            except ValueError:
                methods = []
            if methods and "generateContent" not in methods:
                return False, f"The model '{self.model}' exists but cannot generate content."
            return True, f"The key is accepted and the model '{self.model}' exists."
        if response.status_code == 404:
            return False, f"The model '{self.model}' does not exist for this key. " + self._flash_models()
        if response.status_code in (400, 401, 403):
            return False, f"Google rejected GEMINI_API_KEY (HTTP {response.status_code}). Create a new key in AI Studio."
        return False, f"The Gemini API answered HTTP {response.status_code}."

    def _flash_models(self) -> str:
        """A hint listing the Flash models this key can use, or an empty string."""
        try:
            response = self._http.get(
                f"{API_ROOT}/models", params={"pageSize": 200}, headers={"x-goog-api-key": self.api_key}, timeout=20
            )
            names = [
                str(model.get("name", "")).removeprefix("models/")
                for model in response.json().get("models", [])
                if "generateContent" in (model.get("supportedGenerationMethods") or [])
            ]
        except (httpx.HTTPError, ValueError, AttributeError):
            return ""
        flash = sorted(name for name in names if "flash" in name and "image" not in name and "tts" not in name)
        return ("Flash models this key can use: " + ", ".join(flash[:12]) + ".") if flash else ""
