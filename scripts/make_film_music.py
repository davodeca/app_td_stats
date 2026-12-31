"""Make the films' music from nothing: every note and every drum is worked out here, no recording
or sample of anyone's is used, so the app may play it freely.

    venv/Scripts/python.exe scripts/make_film_music.py

Writes static/films/*.mp3. Three loops of eight bars that fit on top of each other (still, pulse,
drive; the player turns them up with a scene's mood), the drop for the last cuts, a rise that leads
into it, and one hit for a change of ground. 128 beats a minute, C sharp minor. A loop file holds a
little more than one round, because phones add a moment of silence to the start of an MP3; the
player loops from inside it (static/film.js, LOOP).
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

RATE, BPM = 44100, 128
BEAT = 60 / BPM
BAR = 4 * BEAT
LOOP = 8 * BAR  # 15 seconds
OUT = Path(__file__).resolve().parent.parent / "static" / "films"
rng = np.random.default_rng(7)
ROOT = 34.648  # C sharp, one octave above the lowest


def note(steps: float, octave: int = 0) -> float:
    return ROOT * 2 ** (octave + steps / 12)


def blank(seconds: float) -> np.ndarray:
    return np.zeros(int(round(seconds * RATE)), dtype=np.float64)


def put(track: np.ndarray, sound: np.ndarray, at: float, level: float = 1.0, round_: bool = True) -> None:
    """Add a sound at a moment; in a loop, what rings past the end comes back at the start."""
    start = int(round(at * RATE))
    if round_:
        np.add.at(track, (start + np.arange(len(sound))) % len(track), sound * level)
    elif start < len(track):
        part = sound[: len(track) - start]
        track[start:start + len(part)] += part * level


def shape(x: np.ndarray, low: float = 0, high: float = 0, slope: int = 2) -> np.ndarray:
    """Keep what lies between two pitches."""
    freq = np.fft.rfftfreq(len(x), 1 / RATE)
    gain = np.ones_like(freq)
    if high:
        gain /= np.sqrt(1 + (freq / high) ** (2 * slope))
    if low:
        gain *= 1 - 1 / np.sqrt(1 + (freq / low) ** (2 * slope))
    return np.fft.irfft(np.fft.rfft(x) * gain, len(x))


def room(x: np.ndarray, seconds: float, wet: float, high: float = 3500) -> np.ndarray:
    """A dark hall behind the sound."""
    t = np.arange(len(x)) / RATE
    tail = rng.standard_normal(len(x)) * np.exp(-t * 6.9 / seconds)
    tail = shape(tail, 120, high)
    tail /= np.sqrt((tail ** 2).sum())
    return x + wet * np.fft.irfft(np.fft.rfft(x) * np.fft.rfft(tail), len(x))


def times(seconds: float) -> np.ndarray:
    return np.arange(int(seconds * RATE)) / RATE


def saw(freq, t: np.ndarray, detune: float = 0.0) -> np.ndarray:
    phase = np.cumsum(np.broadcast_to(freq * (1 + detune), t.shape)) / RATE
    return 2 * (phase % 1) - 1


def kick(hard: float = 1.0) -> np.ndarray:
    t = times(0.42)
    pitch = 46 + 120 * np.exp(-t * 38)
    body = np.sin(2 * np.pi * np.cumsum(pitch) / RATE) * np.exp(-t * 8.5)
    return np.tanh(body * (1.2 + 2.2 * hard)) * 0.9


def boom(seconds: float = 2.4) -> np.ndarray:
    t = times(seconds)
    pitch = 34 + 40 * np.exp(-t * 9)
    low = np.sin(2 * np.pi * np.cumsum(pitch) / RATE) * np.exp(-t * 2.2)
    dust = shape(rng.standard_normal(len(t)), 60, 420) * np.exp(-t * 7)
    return np.tanh(low * 1.7) * 0.8 + dust * 0.25


def clap() -> np.ndarray:
    t = times(0.28)
    grain = sum(np.where(t >= d, np.exp(-(t - d) * 60), 0) for d in (0, 0.011, 0.023)) + np.exp(-t * 17) * 0.5
    return shape(rng.standard_normal(len(t)), 700, 5200) * grain * 0.6


def hat(length: float = 0.05) -> np.ndarray:
    t = times(length * 3)
    return shape(rng.standard_normal(len(t)), 6500, 12500) * np.exp(-t / length * 2.2) * 0.35


def tick() -> np.ndarray:
    t = times(0.06)
    return (np.sin(2 * np.pi * 2300 * t) * np.exp(-t * 190) + shape(rng.standard_normal(len(t)), 2500, 7000) * np.exp(-t * 260)) * 0.35


def cowbell(freq: float, length: float = 0.34) -> np.ndarray:
    """Two square waves a rough fifth apart: the sound the style is known by."""
    t = times(length)
    tone = np.sign(np.sin(2 * np.pi * freq * t)) + 0.8 * np.sign(np.sin(2 * np.pi * freq * 1.504 * t))
    tone = shape(tone, freq * 0.9, freq * 6)
    return np.tanh(tone * 0.9) * (np.exp(-t * 11) * 0.8 + np.exp(-t * 60) * 0.5)


def bass(freq: float, length: float, to: float | None = None, dirt: float = 3.0) -> np.ndarray:
    t = times(length)
    glide = freq + ((to or freq) - freq) * np.clip((t - length * 0.55) / (length * 0.35), 0, 1)
    tone = np.sin(2 * np.pi * np.cumsum(glide) / RATE)
    edge = np.minimum(1, t / 0.004) * np.minimum(1, (length - t) / 0.03)
    return shape(np.tanh(tone * dirt) * edge * np.exp(-t * 0.9), 0, 900)


def pluck(freq: float, length: float = 0.26) -> np.ndarray:
    t = times(length)
    tone = saw(freq, t, 0.003) + saw(freq, t, -0.004) + 0.5 * saw(freq * 2, t, 0.002)
    return shape(tone, 60, 1100) * np.exp(-t * 13) * 0.35


def bell(freq: float, length: float = 3.2) -> np.ndarray:
    t = times(length)
    parts = ((1, 1, 1.6), (2.01, 0.5, 2.4), (3.02, 0.22, 3.6), (5.4, 0.1, 6))
    return sum(a * np.sin(2 * np.pi * freq * m * t) * np.exp(-t * d) for m, a, d in parts) * np.minimum(1, t / 0.006) * 0.4


# Eight bars: where the bass stands, in steps over the root (C sharp, C sharp, A, G sharp; then again with B).
GROUND = (0, 0, -4, -5, 0, 0, -2, -5)
# The melody over two bars: (sixteenth, step). Written for this film.
TUNE = ((0, 12), (3, 12), (6, 15), (8, 12), (11, 10), (14, 7), (16, 8), (19, 8), (22, 12), (24, 7), (27, 5), (30, 3))
ANSWER = ((0, 12), (3, 15), (6, 19), (8, 17), (11, 15), (14, 12), (16, 8), (19, 10), (22, 12), (24, 11), (26, 11), (28, 7))


def still() -> np.ndarray:
    track = blank(LOOP)
    t = np.arange(len(track)) / RATE
    turn = lambda n: np.sin(2 * np.pi * n * t / LOOP)  # whole turns in one loop, so the seam is silent
    for step, octave, level in ((0, 1, 0.5), (7, 1, 0.26), (0, 2, 0.16), (3, 2, 0.1)):
        near = round(note(step, octave) * LOOP) / LOOP
        for off in (-2, 1, 3):
            f = near + off / LOOP
            track += level * (2 * ((f * t) % 1) - 1) * (0.75 + 0.25 * turn(2 + off % 3))
    track = shape(track, 45, 420) * 0.55 * (0.82 + 0.18 * turn(1))
    for beat in range(32):
        put(track, tick(), beat * BEAT, 0.5 if beat % 2 == 0 else 0.28)
    for bar, step, octave in ((0, 0, 3), (2, 8, 3), (3, 7, 3), (4, 0, 3), (6, 10, 3), (7, 11, 3)):
        put(track, bell(note(step, octave)), bar * BAR, 0.5)
    put(track, boom(3.2), 0, 0.55)
    return room(track, 3.4, 0.55, 2600)


def pulse() -> np.ndarray:
    track = blank(LOOP)
    for bar, ground in enumerate(GROUND):
        at = bar * BAR
        for beat, level in ((0, 1.0), (0.75, 0.5), (2, 0.8), (2.75, 0.42)):  # a heart, not a drum
            put(track, kick(0.1), at + beat * BEAT, level * 0.8)
        for n in range(8):
            put(track, pluck(note(ground + (0, 12, 7, 12, 3, 12, 7, 10)[n], 1)), at + n * BEAT / 2, 0.85 if n % 2 == 0 else 0.6)
            put(track, hat(0.03), at + n * BEAT / 2 + BEAT / 4, 0.35)
        put(track, shape(bass(note(ground, 0), BAR * 0.96, dirt=1.3), 0, 160), at, 0.42)
    return room(track, 1.6, 0.18)


def drums(track: np.ndarray, bars: int, hard: float, round_: bool) -> None:
    for bar in range(bars):
        at = bar * BAR
        for beat in (0, 0.75, 1.5, 2.5) if hard < 0.8 else (0, 1, 2, 3):
            put(track, kick(hard), at + beat * BEAT, 0.95, round_)
        for beat in (1, 3):
            put(track, clap(), at + beat * BEAT, 0.85, round_)
        for n in range(16):
            put(track, hat(0.05 if n % 4 == 2 else 0.028), at + n * BEAT / 4, (0.75, 0.32, 0.6, 0.38)[n % 4], round_)
        if bar % 2:
            for n in range(6):
                put(track, hat(0.02), at + 3.5 * BEAT + n * BEAT / 12, 0.3 + 0.07 * n, round_)


def melody(track: np.ndarray, bars: int, level: float, round_: bool) -> None:
    for pair in range(0, bars, 2):
        for sixteenth, step in (TUNE if pair % 4 == 0 else ANSWER):
            if pair * BAR + sixteenth * BEAT / 4 < bars * BAR:
                put(track, cowbell(note(step, 3)), pair * BAR + sixteenth * BEAT / 4, level, round_)


def drive() -> np.ndarray:
    track = blank(LOOP)
    drums(track, 8, 0.6, True)
    line = blank(LOOP)
    melody(line, 8, 0.3, True)
    for bar, ground in enumerate(GROUND):
        up = note(GROUND[(bar + 1) % 8], 0)
        put(track, bass(note(ground, 0), BEAT * 1.45), bar * BAR, 0.5)
        put(track, bass(note(ground, 0), BEAT * 2.2, up), bar * BAR + 1.5 * BEAT, 0.5)
    return track + room(line, 1.8, 0.35)


CUTS = 7.5  # the fast cuts last four bars; then the title stands while the last hit rings


def drop() -> np.ndarray:
    track = blank(CUTS + 6.5)
    drums(track, 4, 1.0, False)
    line = blank(CUTS + 6.5)
    melody(line, 4, 0.5, False)
    for bar, ground in enumerate((0, 0, -4, -5)):
        for beat, length, to in ((0, 0.95, None), (1, 0.95, None), (2, 1.9, GROUND[(bar + 1) % 4])):
            put(track, bass(note(ground, 0), BEAT * length, note(to, 0) if to is not None else None, 5.0), (bar * 4 + beat) * BEAT, 0.62, False)
    t = times(2.6)
    crash = shape(rng.standard_normal(len(t)), 3000, 11000) * np.exp(-t * 1.9) * 0.3
    put(track, crash, 0, 1, False)
    put(track, crash, CUTS, 1, False)
    put(track, boom(5.0), CUTS, 1.0, False)
    put(line, cowbell(note(12, 3), 0.9), CUTS, 0.6, False)
    for step, octave in ((0, 2), (7, 2), (3, 3)):
        put(line, bell(note(step, octave), 6.0), CUTS, 0.42, False)
    whole = np.tanh((track + room(line, 2.6, 0.45)) * 1.15)
    fade = np.clip((len(whole) / RATE - np.arange(len(whole)) / RATE) / 3.0, 0, 1)
    return whole * fade


def rise() -> np.ndarray:
    t = times(BAR)
    wind = shape(rng.standard_normal(len(t)), 500, 9000) * (t / BAR) ** 2.6 * 0.5
    climb = np.sin(2 * np.pi * np.cumsum(90 + 500 * (t / BAR) ** 3) / RATE) * (t / BAR) ** 2 * 0.2
    return (wind + climb) * np.minimum(1, (BAR - t) / 0.012)


def hit() -> np.ndarray:
    track = blank(2.6)
    put(track, boom(2.4), 0, 0.9, False)
    put(track, cowbell(note(0, 2), 0.7), 0, 0.12, False)
    return room(track, 1.6, 0.3) * np.clip((2.6 - np.arange(len(track)) / RATE) / 0.6, 0, 1)


def save(name: str, sound: np.ndarray, level: float, loop: bool = False, rate: str = "80k") -> None:
    sound = shape(sound, 28)
    sound = sound / np.sqrt((sound ** 2).mean()) * level
    over = np.abs(sound).max()
    if over > 0.9:  # soft at the top instead of cut
        sound = np.tanh(sound / 0.9) * 0.9
    if loop:
        sound = np.concatenate([sound, sound[: int(0.3 * RATE)]])
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "in.wav"
        with wave.open(str(source), "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(RATE)
            file.writeframes((sound * 32767).astype("<i2").tobytes())
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-ac", "1", "-b:a", rate,
                        str(OUT / f"{name}.mp3")], check=True)
    print(f"{name:6} {len(sound) / RATE:6.2f}s  peak {np.abs(sound).max():.2f}  {(OUT / (name + '.mp3')).stat().st_size // 1024} KB")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    save("still", still(), 0.10, True, "64k")
    save("pulse", pulse(), 0.10, True, "64k")
    save("drive", drive(), 0.13, True)
    save("drop", drop(), 0.20, False, "112k")
    save("rise", rise(), 0.10, False, "64k")
    save("hit", hit(), 0.12, False, "64k")
    sys.exit(0)
