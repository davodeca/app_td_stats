"""The films' narrator: the lines of a script become one recording, and the moment each line starts.

The voice is one of the ready-made voices of Google's speech model (nobody's own voice is copied),
asked for through the same key the readings use. One script is one request, because the free limit
counts requests: the lines are read with a long pause between them, and the pauses say where each
line begins. Only the lines go out, never a name, a trade or a picture.
"""
from __future__ import annotations

import base64
import hashlib
import io
import re
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Callable, Optional, Sequence

import httpx
import numpy as np

from .gemini import API_ROOT, GeminiError, classify_429

MODEL = "gemini-3.8-flash-tts"
VOICE = "en-gb-tutor-12"  # British, low and unhurried; from the model's own list of voices
STYLE = ("clear and brisk, like a friend who knows the app showing it to another; confident and warm, close to the "
         "microphone; a quick, even pace with short stops; no drama, never sing-song, never shouted")
PAUSE = " <long pause> "
MAX_WORDS = 400
STEP = 0.01  # seconds per loudness reading
QUIET = 0.28  # the shortest pause that can stand between two lines


class NarratorError(RuntimeError):
    """The recording could not be made. The message is safe to show the admin."""


def words(line: str) -> int:
    return len(re.findall(r"[\w'’]+", line))


def fingerprint(lines: Sequence[str]) -> str:
    """Changes when a word that is said changes, so an old recording is never played over new words."""
    return hashlib.sha256("\n".join(" ".join(line.split()) for line in lines).encode("utf-8")).hexdigest()[:16]


def speak(lines: Sequence[str], api_key: str, model: str = MODEL, voice: str = VOICE, http: Optional[httpx.Client] = None) -> bytes:
    """One request: every line, as a WAV file."""
    if not api_key:
        raise NarratorError("GEMINI_API_KEY is not set on the server, so the narrator cannot read this.")
    if sum(map(words, lines)) > MAX_WORDS:
        raise NarratorError(f"The narrator reads at most {MAX_WORDS} words. Shorten the script.")
    text = PAUSE.join(re.sub(r"[<>|]", " ", line).strip() for line in lines)
    body = {
        "model": model,
        "input": [{"type": "user_input", "content": [
            {"type": "text", "text": text, "annotations": [{"type": "speech_metadata", "style": STYLE}]}]}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": [{"voice": voice}]},
    }
    client = http or httpx.Client(timeout=180.0)
    try:
        response = client.post(f"{API_ROOT}/interactions", json=body, headers={"x-goog-api-key": api_key})
    except httpx.HTTPError as exc:
        raise NarratorError("The voice service did not answer. Try again in a minute.") from exc
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code == 429:
        exc = classify_429(payload if isinstance(payload, dict) else {})
        raise NarratorError("The free voice limit for today is used up. Try again tomorrow." if exc.kind == "quota_exhausted"
                            else "The voice service is busy. Try again in a minute.")
    if response.status_code >= 400:
        raise NarratorError(f"The voice service refused the request (HTTP {response.status_code}).")
    data = _audio_in(payload)
    if not data:
        raise NarratorError("The voice service answered without a recording. Try again.")
    return data


def _audio_in(payload: object) -> bytes:
    """The recording, wherever the answer keeps it: the first long base64 `data` beside an audio type."""
    if isinstance(payload, dict):
        data, kind = payload.get("data"), str(payload.get("mime_type") or payload.get("type") or "")
        if isinstance(data, str) and len(data) > 1000 and "audio" in kind:
            return base64.b64decode(data)
        for value in payload.values():
            if found := _audio_in(value):
                return found
    if isinstance(payload, list):
        for value in payload:
            if found := _audio_in(value):
                return found
    return b""


def samples_of(wav: bytes) -> tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(wav)) as file:
        if file.getsampwidth() != 2:
            raise NarratorError("The recording came in a format the app does not read.")
        data = np.frombuffer(file.readframes(file.getnframes()), dtype="<i2").astype(np.float32) / 32768
        channels, rate = file.getnchannels(), file.getframerate()
    return (data.reshape(-1, channels).mean(axis=1) if channels > 1 else data), rate


def pauses(sound: np.ndarray, rate: int) -> tuple[list[tuple[float, float]], float, float]:
    """Every pause inside the recording, and when speech starts and ends."""
    size = max(1, int(rate * STEP))
    loud = np.sqrt(np.add.reduceat(sound ** 2, np.arange(0, len(sound), size)) / size)
    floor = max(0.004, float(np.percentile(loud, 95)) * 0.06)
    spoken = np.flatnonzero(loud > floor)
    if not len(spoken):
        raise NarratorError("The recording is silent. Try again.")
    gaps = [(a, b) for a, b in zip(spoken[:-1], spoken[1:]) if (b - a) * STEP >= QUIET]
    return [(a * STEP + STEP, b * STEP) for a, b in gaps], spoken[0] * STEP, spoken[-1] * STEP + STEP


def cues(lines: Sequence[str], sound: np.ndarray, rate: int) -> list[list[float]]:
    """When each line starts and ends. Of all the pauses, the ones that split the recording into
    lines as long as their words say, and that are long themselves, are the ones between lines."""
    found, first, last = pauses(sound, rate)
    need = len(lines) - 1
    if len(found) < need:
        raise NarratorError("The narrator ran two lines together. Try again.")
    weight = [max(1, len(re.sub(r"\W", "", line))) + 4 for line in lines]
    talk = (last - first) - sum(b - a for a, b in found)
    pace = talk / sum(weight)
    longest = max((b - a for a, b in found), default=1.0)

    def spoken(a: float, b: float) -> float:
        return (b - a) - sum(min(e, b) - max(s, a) for s, e in found if s >= a and e <= b)

    # best[i] = the cheapest way to have the first `row` lines end at pause i
    best: list[tuple[float, list[int]]] = []
    for row in range(need):
        now = []
        for i, (start, end) in enumerate(found):
            choices = [(0.0, [])] if row == 0 else [(c, p) for c, p in best if p and p[-1] < i]
            options = []
            for cost, path in choices:
                begin = first if not path else found[path[-1]][1]
                off = spoken(begin, start) / (weight[row] * pace)
                options.append((cost + abs(np.log(max(off, 0.05))) + (1 - (end - start) / longest), path + [i]))
            now.append(min(options, key=lambda o: o[0]) if options else (float("inf"), []))
        best = now
    if need == 0:
        return [[round(first, 3), round(last, 3)]]
    ends = []
    for cost, path in best:
        if path:
            off = spoken(found[path[-1]][1], last) / (weight[-1] * pace)
            ends.append((cost + abs(np.log(max(off, 0.05))), path))
    path = min(ends, key=lambda e: e[0])[1]
    starts = [first] + [found[i][1] for i in path]
    stops = [found[i][0] for i in path] + [last]
    return [[round(max(0.0, a - 0.04), 3), round(b + 0.12, 3)] for a, b in zip(starts, stops)]


def mp3(wav: bytes, ffmpeg_bin: str) -> bytes:
    """Smaller to send, evened out in loudness. Mono, 64 kbit/s."""
    with tempfile.TemporaryDirectory() as folder:
        source, out = Path(folder) / "in.wav", Path(folder) / "out.mp3"
        source.write_bytes(wav)
        command = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(source), "-af",
                   "highpass=f=70,acompressor=threshold=-20dB:ratio=2.5:attack=8:release=120,loudnorm=I=-17:TP=-1.5:LRA=7",
                   "-ar", "44100", "-ac", "1", "-b:a", "64k", str(out)]
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            raise NarratorError("The recording could not be saved as a sound file.") from exc
        return out.read_bytes()


def record(lines: Sequence[str], api_key: str, ffmpeg_bin: str, speaker: Callable[..., bytes] = speak) -> tuple[bytes, dict]:
    """The recording as MP3, and what a film keeps about it."""
    lines = [" ".join(line.split()) for line in lines]
    if not lines:
        raise NarratorError("There is nothing for the narrator to say. Write at least one line.")
    wav = speaker(lines, api_key)
    sound, rate = samples_of(wav)
    return mp3(wav, ffmpeg_bin), {"of": fingerprint(lines), "cues": cues(lines, sound, rate), "length": round(len(sound) / rate, 3)}
