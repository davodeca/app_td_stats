"""Thin Groq REST client: the second reader of every capture, and the stand-in when Gemini is used up.

Groq speaks the OpenAI chat-completions dialect. The key travels in the
Authorization header, never in a URL. Errors are GeminiError (as GroqError) with
the same kinds, so the reading code treats both readers alike.
"""
from __future__ import annotations

import base64
import io
import json
import time
from typing import Callable, Optional

import httpx
from PIL import Image

from .gemini import GeminiError, MAX_RATE_LIMIT_WAITS, MAX_WAIT_SECONDS, NETWORK_BACKOFF

API_ROOT = "https://api.groq.com/openai/v1"
# Groq refuses base64 images over about 4 MB; stay below with room for the data-URL prefix.
MAX_IMAGE_B64 = 3_800_000


class GroqError(GeminiError):
    """Same kinds as GeminiError: not_configured | rate_limited | quota_exhausted | network | bad_response | model_not_found"""


def json_schema(schema: dict) -> dict:
    """Gemini's schema dialect (OpenAPI 3.0: "nullable": true) as plain JSON Schema."""
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key == "nullable":
            continue
        if key == "properties":
            out[key] = {name: json_schema(sub) for name, sub in value.items()}
        elif key == "items":
            out[key] = json_schema(value)
        elif key == "type":
            out[key] = value.lower() if isinstance(value, str) else value
        else:
            out[key] = value
    if schema.get("nullable") and isinstance(out.get("type"), str):
        out["type"] = [out["type"], "null"]
    if "enum" in out and schema.get("nullable"):
        out["enum"] = list(out["enum"]) + [None]
    return out


def fit_image(data: bytes, mime_type: str) -> tuple[bytes, str]:
    """The image as Groq will take it: unchanged when small enough, else a sharp JPEG, smaller if need be."""
    if len(data) * 4 // 3 < MAX_IMAGE_B64:
        return data, mime_type
    with Image.open(io.BytesIO(data)) as opened:
        image = opened.convert("RGB")
    quality, scale = 95, 1.0
    while True:
        shown = image if scale == 1.0 else image.resize(
            (round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        shown.save(out, "JPEG", quality=quality, subsampling=0)  # no chroma subsampling: thin digits stay crisp
        if len(out.getvalue()) * 4 // 3 < MAX_IMAGE_B64 or scale < 0.3:
            return out.getvalue(), "image/jpeg"
        scale *= 0.85


def classify_429(response: httpx.Response) -> GroqError:
    """A daily limit (not worth waiting for) or a per-minute one (worth it)."""
    try:
        message = str((response.json().get("error") or {}).get("message", ""))
    except (ValueError, AttributeError):
        message = ""
    lowered = message.lower()
    if "per day" in lowered or "(rpd)" in lowered or "(tpd)" in lowered:
        return GroqError("quota_exhausted", "The Groq daily limit for this key is used up.")
    try:
        delay = float(response.headers.get("retry-after", ""))
    except ValueError:
        delay = None
    return GroqError("rate_limited", "The Groq per-minute rate limit was reached.", retry_after=delay)


class GroqClient:
    provider = "groq"

    def __init__(
        self, api_key: str, model: str, http: Optional[httpx.Client] = None, timeout: float = 120.0,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.api_key = api_key
        self.model = model
        self._http = http or httpx.Client(timeout=timeout)
        self._sleep = sleep
        self.on_wait: Optional[Callable[[float, str], None]] = None

    @property
    def ready(self) -> bool:
        return bool(self.api_key and self.model)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _post_once(self, body: dict) -> str:
        try:
            response = self._http.post(f"{API_ROOT}/chat/completions", json=body, headers=self._headers())
        except httpx.HTTPError as exc:
            raise GroqError("network", f"Could not reach the Groq API ({type(exc).__name__}).") from exc
        if response.status_code == 429:
            raise classify_429(response)
        if response.status_code >= 500:
            raise GroqError("network", f"The Groq API is unavailable (HTTP {response.status_code}).")
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code >= 400:
            detail = str((payload.get("error") or {}).get("message", ""))[:300] if isinstance(payload, dict) else ""
            if response.status_code == 404 or "model_not_found" in str(payload) or "does not exist" in detail:
                raise GroqError("model_not_found", f"Groq does not know the model '{self.model}'. "
                                                   "Set GROQ_MODEL to a current vision model id.")
            if response.status_code in (401, 403):
                raise GroqError("not_configured", "Groq rejected the API key.")
            raise GroqError("bad_response", f"Groq rejected the request (HTTP {response.status_code}). {detail}".strip())
        try:
            text = payload["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise GroqError("bad_response", "Groq returned no usable content.") from exc
        if not text.strip():
            raise GroqError("bad_response", "Groq returned an empty answer.")
        return text

    def _generate(self, body: dict, patient: bool) -> str:
        if not self.ready:
            missing = "GROQ_API_KEY" if not self.api_key else "GROQ_MODEL"
            raise GroqError("not_configured", f"{missing} is not set on the server.")
        rate_waits = network_tries = 0
        while True:
            try:
                return self._post_once(body)
            except GroqError as exc:
                if not patient:
                    raise
                if exc.kind == "rate_limited" and rate_waits < MAX_RATE_LIMIT_WAITS:
                    rate_waits += 1
                    wait = min((exc.retry_after or 20.0) + 1.0, MAX_WAIT_SECONDS)
                    reason = "the second reader's per-minute limit"
                elif exc.kind == "network" and network_tries < len(NETWORK_BACKOFF):
                    wait = NETWORK_BACKOFF[network_tries]
                    network_tries += 1
                    reason = "the second reader to become reachable again"
                else:
                    raise
                if self.on_wait:
                    self.on_wait(wait, reason)
                self._sleep(wait)

    def extract(
        self, image_bytes: bytes, mime_type: str, instruction: str, schema: dict, patient: bool = True,
    ) -> dict:
        """One schema-bound vision call at temperature 0. Returns the parsed JSON object.

        Asks for the schema itself (best effort, not strict: the schema has optional
        cells); a model that refuses json_schema is asked again in JSON object mode,
        with the schema spelled out in the instruction.
        """
        data, mime = fit_image(image_bytes, mime_type)
        url = f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"

        def body(text: str, response_format: dict) -> dict:
            return {
                "model": self.model,
                "temperature": 0,
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": text},
                    {"type": "image_url", "image_url": {"url": url}},
                ]}],
                "response_format": response_format,
            }

        shaped = {"type": "json_schema", "json_schema": {"name": "reading", "schema": json_schema(schema), "strict": False}}
        try:
            text = self._generate(body(instruction, shaped), patient)
        except GroqError as exc:
            if exc.kind != "bad_response" or not any(w in str(exc).lower() for w in ("response_format", "json_schema", "schema")):
                raise
            spelled = instruction + "\nAnswer with one JSON object that follows this JSON Schema:\n" + json.dumps(json_schema(schema))
            text = self._generate(body(spelled, {"type": "json_object"}), patient)
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise GroqError("bad_response", "Groq did not return valid JSON for the schema.") from exc
        if not isinstance(parsed, dict):
            raise GroqError("bad_response", "Groq returned JSON that is not an object.")
        return parsed

    def structured(self, prompt: str, schema: dict, patient: bool = False, timeout: Optional[float] = None) -> dict:
        """One schema-bound text call (no image). The timeout is the client's own."""
        def body(text: str, response_format: dict) -> dict:
            return {"model": self.model, "temperature": 0.3, "messages": [{"role": "user", "content": text}],
                    "response_format": response_format}

        shaped = {"type": "json_schema", "json_schema": {"name": "answer", "schema": json_schema(schema), "strict": False}}
        try:
            text = self._generate(body(prompt, shaped), patient)
        except GroqError as exc:
            if exc.kind != "bad_response" or "schema" not in str(exc).lower() and "response_format" not in str(exc).lower():
                raise
            spelled = prompt + "\nAnswer with one JSON object that follows this JSON Schema:\n" + json.dumps(json_schema(schema))
            text = self._generate(body(spelled, {"type": "json_object"}), patient)
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise GroqError("bad_response", "Groq did not return valid JSON for the schema.") from exc
        if not isinstance(parsed, dict):
            raise GroqError("bad_response", "Groq returned JSON that is not an object.")
        return parsed

    def check_model(self) -> tuple[bool, str]:
        """Ask Groq whether the key works and the model exists. Uses no generation quota."""
        if not self.api_key:
            return False, "GROQ_API_KEY is not set."
        if not self.model:
            return False, "GROQ_MODEL is not set."
        try:
            response = self._http.get(f"{API_ROOT}/models/{self.model}", headers=self._headers(), timeout=20)
        except httpx.HTTPError as exc:
            return False, f"Could not reach the Groq API ({type(exc).__name__})."
        if response.status_code == 200:
            return True, f"The key is accepted and the model '{self.model}' exists."
        if response.status_code == 404:
            return False, f"The model '{self.model}' does not exist on Groq. Pick a vision model from console.groq.com/docs/vision."
        if response.status_code in (401, 403):
            return False, f"Groq rejected the key (HTTP {response.status_code})."
        return False, f"The Groq API answered HTTP {response.status_code}."
