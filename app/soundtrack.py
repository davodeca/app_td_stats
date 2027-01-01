"""Two songs of the admin's own become one soundtrack for a film.

The best part of each is found by listening for where it is loud for long and where it suddenly
becomes so. The first song plays its best part whole, hands over on a cut of the film, and the
second one is at full strength from that moment; the two meet only in the seconds around their
best parts, the first without its bass so they never fight over it. numpy and ffmpeg, no web here.
"""
from __future__ import annotations

import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np

RATE, EAR = 44100, 11025  # the mix, and what is enough to listen with
STEP = 0.1  # seconds per loudness reading
SHORTEST, LONGEST = 20, 600  # seconds a song may last
MEET = 1.6  # seconds the two are heard together
LEAD = 0.6  # the first one fades in this fast
TAIL = 4.0  # the second one plays on after the last picture, and fades
LOUD = 0.14  # how strong both stand in the mix (root mean square)
# A file may only be a sound: no playlist that makes ffmpeg open other files or addresses.
ONLY = ("-protocol_whitelist", "file", "-format_whitelist", "mp3,mov,wav,ogg,flac,aac,matroska")

class SoundError(ValueError):
    """Something the admin can put right. The message is safe to show."""


@dataclass(frozen=True)
class Plan:
    """Where each song is cut, in seconds of the song itself, and when they change in the film."""

    first: tuple[float, float]
    second: tuple[float, float]
    change: float
    length: float


def decode(path: Path, ffmpeg_bin: str, rate: int, channels: int, start: float = 0, long: Optional[float] = None) -> np.ndarray:
    """The song as numbers, one row per ear."""
    command = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", *ONLY, "-ss", f"{max(0.0, start):.3f}", "-i", str(path), "-map", "0:a:0",
               "-t", f"{long if long is not None else LONGEST + 1:.3f}", "-ac", str(channels), "-ar", str(rate), "-f", "f32le", "-"]
    try:
        raw = subprocess.run(command, check=True, capture_output=True, timeout=120).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise SoundError("That file could not be played. Use an MP3, M4A, WAV, OGG or FLAC.") from exc
    return np.frombuffer(raw[: len(raw) // (4 * channels) * 4 * channels], dtype="<f4").reshape(-1, channels).T


def listen(path: Path, ffmpeg_bin: str) -> np.ndarray:
    """The whole song, small, once it is clear that it can be used."""
    song = decode(path, ffmpeg_bin, EAR, 1)[0]
    if len(song) < SHORTEST * EAR:
        raise SoundError(f"A song has to last at least {SHORTEST} seconds.")
    if len(song) > LONGEST * EAR:
        raise SoundError(f"A song can last {LONGEST // 60} minutes at most.")
    if np.abs(song).max() < 0.01:
        raise SoundError("That file is silent.")
    return song


def _levels(song: np.ndarray, step: float) -> np.ndarray:
    size = int(EAR * step)
    return np.sqrt(np.add.reduceat(song ** 2, np.arange(0, len(song), size)) / size)


def onset(song: np.ndarray, near: float, within: float = 0.4) -> float:
    """The hardest beat close to a moment: a cut there is heard as meant."""
    fine = 0.02
    level = np.log(_levels(song, fine) + 1e-3)
    jump = np.maximum(0, level[2:] - level[:-2])
    a, b = max(0, int((near - within) / fine)), int((near + within) / fine)
    return near if b <= a or not len(jump[a:b]) or jump[a:b].max() <= 0 else round((a + int(np.argmax(jump[a:b])) + 1) * fine, 3)


def best_part(song: np.ndarray, long: float) -> float:
    """Where the strongest stretch of this length starts."""
    level = _levels(song, STEP)
    level = np.convolve(level / max(1e-6, np.percentile(level, 95)), np.ones(7) / 7, "same")
    size, side = int(long / STEP), int(4 / STEP)
    last = len(level) - size
    if last <= 0:
        return 0.0
    total = np.concatenate([[0], np.cumsum(level)])
    mean = lambda a, b: (total[b] - total[a]) / max(1, b - a)
    score = [mean(s, s + size) + 0.35 * (mean(s, min(len(level), s + side)) - mean(max(0, s - side), s) if s else 0)
             + 0.12 * (mean(max(s, s + size - side), s + size) - mean(s + size, min(len(level), s + size + side))) for s in range(last + 1)]
    return max(0.0, onset(song, int(np.argmax(score)) * STEP))


def plan(first: np.ndarray, second: np.ndarray, film: float, cuts: list[float], start: tuple[Optional[float], Optional[float]] = (None, None),
         turn: Optional[float] = None) -> Plan:
    """The change falls on `turn`, or on the film's cut nearest to its middle. `start` is where the admin says a best part begins."""
    change = turn or min((c for c in cuts if 0.3 * film <= c <= 0.7 * film), key=lambda c: abs(c - film / 2), default=film / 2)
    pieces = []
    for song, long, said in ((first, change, start[0]), (second, film - change + TAIL, start[1])):
        most = len(song) / EAR
        at = best_part(song, min(long, most)) if said is None else said
        if at > most - 5:
            raise SoundError("That moment is past the end of the song.")
        pieces.append((at, min(at + long, most)))
    return Plan(pieces[0], pieces[1], round(change, 3), round(change + pieces[1][1] - pieces[1][0], 3))


def _bass(sound: np.ndarray, low: float) -> np.ndarray:
    """What lies under `low`, gently cut."""
    size = sound.shape[1]
    gain = 1 / (1 + (np.fft.rfftfreq(size, 1 / RATE) / low) ** 4)
    return np.fft.irfft(np.fft.rfft(sound, axis=1) * gain, size, axis=1)


def _even(sound: np.ndarray) -> np.ndarray:
    return sound * (LOUD / max(1e-4, float(np.sqrt((sound ** 2).mean()))))


def blend(first: Path, second: Path, how: Plan, ffmpeg_bin: str) -> np.ndarray:
    """The two parts as one sound. In `first` there is MEET more after its part, in `second` as much before."""
    out = np.zeros((2, int(how.length * RATE)))
    one = _even(decode(first, ffmpeg_bin, RATE, 2, how.first[0], how.first[1] - how.first[0] + MEET))
    ahead = min(MEET, how.second[0])
    two = _even(decode(second, ffmpeg_bin, RATE, 2, how.second[0] - ahead, how.second[1] - how.second[0] + ahead))
    part = min(one.shape[1], int((how.first[1] - how.first[0]) * RATE))
    at = int(how.change * RATE) - part  # a short song comes in late rather than being stretched
    one = one.copy()
    one[:, : int(LEAD * RATE)] *= np.sin(np.linspace(0, np.pi / 2, int(LEAD * RATE)))
    rest = one[:, part:]
    if rest.shape[1]:  # it leaves without its bass, which belongs to the other one now
        bass = _bass(one[:, max(0, part - RATE):], 180)[:, -rest.shape[1]:]
        t = np.linspace(0, 1, rest.shape[1])
        one[:, part:] = (rest - bass * np.minimum(1, t * 12)) * np.cos(t * np.pi / 2)
    end = min(out.shape[1], at + one.shape[1])
    out[:, at:end] += one[:, : end - at]
    lead = int(ahead * RATE)
    two = two.copy()
    if lead:
        t = np.linspace(0, 1, lead)
        two[:, :lead] = (two[:, :lead] - _bass(two[:, : lead + RATE], 180)[:, :lead] * (1 - np.clip((t - 0.96) / 0.04, 0, 1))) * np.sin(t * np.pi / 2) ** 2
    start = int(how.change * RATE) - lead
    take = min(two.shape[1], out.shape[1] - start)
    out[:, start:start + take] += two[:, :take]
    fade = int(min(TAIL * 0.9, how.length / 4) * RATE)
    out[:, -fade:] *= np.cos(np.linspace(0, np.pi / 2, fade))
    return np.tanh(out * 1.15) / 1.15 * 0.95


def make(first: Path, second: Path, how: Plan, ffmpeg_bin: str) -> bytes:
    """The soundtrack as an MP3."""
    sound = blend(first, second, how, ffmpeg_bin)
    with tempfile.TemporaryDirectory() as folder:
        source, out = Path(folder) / "mix.wav", Path(folder) / "mix.mp3"
        with wave.open(str(source), "wb") as file:
            file.setnchannels(2)
            file.setsampwidth(2)
            file.setframerate(RATE)
            file.writeframes((np.clip(sound, -1, 1).T * 32767).astype("<i2").tobytes())
        try:
            subprocess.run([ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(source), "-b:a", "160k", str(out)],
                           check=True, capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError) as exc:
            raise SoundError("The mix could not be saved. Try again.") from exc
        return out.read_bytes()


def moment(text: str) -> Optional[float]:
    """"1:05" or "65" as seconds; empty means the app looks for it."""
    text = text.strip().replace(",", ".")
    if not text:
        return None
    try:
        minutes, _, seconds = text.rpartition(":")
        value = (int(minutes) if minutes else 0) * 60 + float(seconds)
    except ValueError as exc:
        raise SoundError("Write the moment like 1:05.") from exc
    if not 0 <= value <= LONGEST or value != value:
        raise SoundError("Write the moment like 1:05.")
    return value


def clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"
