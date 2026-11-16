"""Thin Gemini REST client. Server-side only; the key never reaches a browser.

The key travels in a request header, never in a URL, so it cannot end up in an
access log or an error message. Call counting for the daily budget is done by
the caller (services.py), which knows the database.
"""
from __future__ import annotations

import base64
import json
from typing import Optional

import httpx

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"


class GeminiError(Exception):
    """kind: not_configured | rate_limited | network | bad_response"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


class GeminiClient:
    def __init__(self, api_key: str, model: str, http: Optional[httpx.Client] = None, timeout: float = 90.0):
        self.api_key = api_key
        self.model = model
        self._http = http or httpx.Client(timeout=timeout)

    @property
    def ready(self) -> bool:
        """Both the key and the model name are configured."""
        return bool(self.api_key and self.model)

    def _generate(self, body: dict) -> str:
        if not self.ready:
            missing = "GEMINI_API_KEY" if not self.api_key else "GEMINI_MODEL"
            raise GeminiError("not_configured", f"{missing} is not set on the server.")
        url = f"{API_ROOT}/models/{self.model}:generateContent"
        try:
            response = self._http.post(url, json=body, headers={"x-goog-api-key": self.api_key})
        except httpx.HTTPError as exc:
            raise GeminiError("network", f"Could not reach the Gemini API ({type(exc).__name__}).") from exc
        if response.status_code == 429:
            raise GeminiError("rate_limited", "The Gemini API rate limit or daily quota was reached.")
        if response.status_code >= 500:
            raise GeminiError("network", f"The Gemini API is unavailable (HTTP {response.status_code}).")
        if response.status_code >= 400:
            try:
                detail = str(response.json().get("error", {}).get("message", ""))[:300]
            except ValueError:
                detail = ""
            raise GeminiError("bad_response", f"Gemini rejected the request (HTTP {response.status_code}). {detail}".strip())
        try:
            parts = response.json()["candidates"][0]["content"]["parts"]
            text = "".join(part.get("text", "") for part in parts)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise GeminiError("bad_response", "Gemini returned no usable content.") from exc
        if not text.strip():
            raise GeminiError("bad_response", "Gemini returned an empty answer.")
        return text

    def extract(self, image_bytes: bytes, mime_type: str, instruction: str, schema: dict) -> dict:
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
        text = self._generate(body)
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise GeminiError("bad_response", "Gemini did not return valid JSON for the schema.") from exc
        if not isinstance(data, dict):
            raise GeminiError("bad_response", "Gemini returned JSON that is not an object.")
        return data

    def text(self, prompt: str) -> str:
        """One text-only call (the weekly review)."""
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.4},
        }
        return self._generate(body).strip()
