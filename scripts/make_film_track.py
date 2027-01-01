"""Make the introduction's soundtrack: one piece with two sides, worked out note by note here.

    venv/Scripts/python.exe scripts/make_film_track.py

Writes static/films/two-sides.mp3. No recording, sample or melody of anyone's is used, so the app may
play it freely. 144 beats a minute, C sharp minor, both sides on the same beat, so the change between
them is one clean bar:

    bars  0 to  5   the first side comes in: a low riff behind a wall that comes down
    bars  6 to 13   its best part, whole: heavy, slow-footed, half time
    bars 14 to 17   the drums step out, the riff stays
    bars 18 to 26   the best part again, higher up
    bar  27         the turn: the riff rings out, a breath, silence on the last half beat
    bars 28 to 35   the second side's best part, whole: twice as quick, a music box over wide chords
    bars 36 to 37   it opens up
    bars 38 to 42   and comes back for the end
    bar  43         the last hit, and its echo

The moments the player needs are in app/films.py (TWO), and a test holds the two together.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from make_film_music import OUT, RATE, bell, boom, clap, cowbell, hat, kick, note, saw, shape, times  # noqa: E402

BPM = 144
BEAT = 60 / BPM
BAR = 4 * BEAT
S = BEAT / 4  # a sixteenth
CHANGE, END, RING = 28, 43, 5.0  # bars, bars, seconds
WALL, REST, OPEN = range(0, 6), range(14, 18), range(36, 38)  # bars
LENGTH = END * BAR + RING
rng = np.random.default_rng(11)


class Bus:
    """Left and right, added to at a moment."""

    def __init__(self) -> None:
        self.x = np.zeros((2, int(LENGTH * RATE) + RATE))

    def put(self, sound: np.ndarray, at: float, level: float = 1.0, pan: float = 0.0) -> None:
        start = int(round(at * RATE))
        both = sound if sound.ndim == 2 else np.stack([sound, sound])
        part = both[:, : self.x.shape[1] - start]
        self.x[:, start:start + part.shape[1]] += part * level * np.array([[1 - max(0, pan)], [1 + min(0, pan)]])


def hall(x: np.ndarray, seconds: float, wet: float, high: float = 5000) -> np.ndarray:
    """The same room heard with two ears."""
    out = []
    for side in x:
        t = np.arange(len(side)) / RATE
        tail = shape(rng.standard_normal(len(side)) * np.exp(-t * 6.9 / seconds), 160, high)
        tail /= np.sqrt((tail ** 2).sum())
        size = 2 * len(side)
        out.append(side + wet * np.fft.irfft(np.fft.rfft(side, size) * np.fft.rfft(tail, size), size)[: len(side)])
    return np.stack(out)


def chord(step: float, length: float, muted: bool) -> np.ndarray:
    """A low riff note: root, fifth and octave through a hard clip and a speaker's narrow throat, played twice."""
    t, sides = times(length), []
    for side in (-1, 1):
        tone = sum(level * saw(note(step + up, 1), t, side * off) for up, level, off in ((0, 1.0, 0.0016), (7, 0.7, 0.0022), (12, 0.55, 0.003)))
        pick = shape(rng.standard_normal(len(t)), 1200, 5200) * np.exp(-t * 190) * 0.7
        body = np.exp(-t * (17 if muted else 1.1))
        tone = np.tanh((tone * body + pick) * (4.2 if muted else 5.5))
        sides.append(shape(tone, 75, 4200 if not muted else 2600, 3) * np.minimum(1, (length - t) / 0.012))
    return np.stack(sides)


def snare() -> np.ndarray:
    t = times(0.34)
    skin = np.sin(2 * np.pi * np.cumsum(185 + 90 * np.exp(-t * 45)) / RATE) * np.exp(-t * 17)
    return np.tanh(skin * 1.1 + shape(rng.standard_normal(len(t)), 900, 9000) * np.exp(-t * 15) * 0.75) * 0.75


def crash(length: float = 2.8) -> np.ndarray:
    t = times(length)
    return np.stack([shape(rng.standard_normal(len(t)), 3200, 12500) * np.exp(-t * 1.9) * 0.3 for _ in range(2)])


def sub(step: float, length: float, dirt: float = 1.6) -> np.ndarray:
    t = times(length)
    edge = np.minimum(1, t / 0.004) * np.minimum(1, (length - t) / 0.02)
    return shape(np.tanh(np.sin(2 * np.pi * note(step, 0) * t) * dirt), 0, 260) * edge


def growl(step: float, length: float) -> np.ndarray:
    """A bass that turns over itself: saws a hair apart."""
    t = times(length)
    edge = np.minimum(1, t / 0.005) * np.minimum(1, (length - t) / 0.02)
    return np.stack([shape(np.tanh((saw(note(step, 1), t, side * 0.006) + saw(note(step, 1), t, side * -0.004)) * 1.2), 90, 900) * edge for side in (-1, 1)])


def wide(steps: tuple, length: float) -> np.ndarray:
    """Seven saws a voice, spread from ear to ear."""
    t, out = times(length), np.zeros((2, len(times(length))))
    for step in steps:
        for n, off in enumerate((-0.011, -0.007, -0.003, 0, 0.0035, 0.0075, 0.0115)):
            tone, place = saw(note(step, 3), t + n * 0.0137, off), n / 6
            out += np.stack([tone * (1 - 0.75 * place), tone * (0.25 + 0.75 * place)])
    edge = np.minimum(1, t / 0.012) * np.minimum(1, (length - t) / 0.05)
    return np.stack([shape(side, 220, 6200) for side in out]) * edge * 0.055


def box(step: float, length: float = 1.1) -> np.ndarray:
    """A music box: one plucked tooth of metal."""
    t, f = times(length), note(step, 4)
    return (np.sin(2 * np.pi * f * t) * np.exp(-t * 5.5) + 0.45 * np.sin(2 * np.pi * f * 2.76 * t) * np.exp(-t * 15)
            + 0.2 * np.sin(2 * np.pi * f * 5.4 * t) * np.exp(-t * 30)) * np.minimum(1, t / 0.002) * 0.5


# The first side's riff over two bars: (sixteenth, step, sixteenths long, muted). Written for this film.
RIFF = ((0, 0, 3, False), (3, 0, 1, True), (4, 0, 1, True), (6, 3, 2, False), (8, 0, 1, True), (9, 0, 1, True), (10, 1, 4, False), (14, 0, 1, True), (15, 0, 1, True),
        (16, 0, 3, False), (19, 0, 1, True), (20, 0, 1, True), (22, 5, 2, False), (24, 6, 2, False), (26, 3, 3, False), (29, -2, 3, False))
CALL = ((2, 12), (5, 15), (8, 12), (11, 13), (18, 12), (21, 17), (24, 18), (27, 15))  # over it, high and far away

# The second side: where the bass stands, two bars each, and the chord over it.
GROUND = ((0, (0, 3, 7, 12)), (-4, (-4, 0, 3, 8)), (-7, (-7, 0, 5, 8)), (-5, (-5, -1, 2, 7)))
# One tune inside another: the same turn in quarters, then in eighths, then in sixteenths, like the doll it is named for.
DOLL = (0, 3, 2, 0, -1, 0, 7, 3)


def first(low: Bus, mid: Bus, far: Bus) -> None:
    for pair in range(14):
        at, full = pair * 2 * BAR, pair * 2 not in WALL
        for six, step, long, muted in RIFF:
            if pair == 13 and six >= 16:  # the turn has this bar
                break
            sound = chord(step, long * S * (0.98 if not muted else 0.9), muted)
            if not full:  # behind a wall that comes down
                sound = np.stack([shape(side, 60, 260 + 260 * pair + 24 * six) for side in sound]) * 1.5
            mid.put(sound, at + six * S, 0.36 if full else 0.34)
            if full and not muted:
                low.put(sub(step, long * S), at + six * S, 0.42)
        if full and pair * 2 not in REST:
            for six, step in CALL:
                if pair < 13 or six < 16:
                    far.put(cowbell(note(step + (5 if pair > 8 and pair % 2 else 0), 3), 0.3), at + six * S, 0.17, 0.35 if six % 2 else -0.35)
    for bar in range(WALL.stop, CHANGE - 1):
        at = bar * BAR
        if bar in REST:
            low.put(kick(0.9), at, 0.8)
            for n in range(4):
                mid.put(hat(0.05), at + (n + 0.5) * BEAT, 0.4, -0.25)
            continue
        for beat, level in ((0, 1.0), (0.75, 0.7), (2.5, 0.9)) + (((3.25, 0.7),) if bar % 2 else ()):
            low.put(kick(0.9), at + beat * BEAT, 0.95 * level)
        low.put(snare(), at + 2 * BEAT, 0.95)
        far.put(clap(), at + 2 * BEAT, 0.3)
        for n in range(8):
            mid.put(hat(0.06 if n % 4 == 2 else 0.035), at + n * BEAT / 2, 0.6 if n % 2 == 0 else 0.4, 0.25)
        if bar % 4 == 3:
            for n in range(4):
                low.put(snare(), at + (3 + n / 4) * BEAT, 0.3 + 0.13 * n)
    for bar in WALL:
        for n in range(4 if bar < 3 else 8):
            mid.put(hat(0.03), bar * BAR + n * BEAT / (1 if bar < 3 else 2), 0.3, -0.25)
    for bar in (WALL.stop, REST.stop):  # the bar before it opens, and the moment it does
        for n in range(8):
            low.put(snare(), (bar - 1) * BAR + (2 + n / 4) * BEAT, 0.1 + 0.07 * n)
        far.put(crash(), bar * BAR, 0.9)
    far.put(crash(), (WALL.stop + 4) * BAR, 0.6)
    far.put(crash(), (REST.stop + 4) * BAR, 0.6)


def turn(low: Bus, mid: Bus, far: Bus) -> None:
    """One bar: the riff rings out, the air is drawn in, nothing for half a beat."""
    at = (CHANGE - 1) * BAR
    low.put(kick(1), at, 1)
    low.put(boom(1.6), at, 0.7)
    far.put(crash(1.4), at, 0.6)
    ring = chord(0, 3.4 * BEAT, False)
    t = times(3.4 * BEAT)[: ring.shape[1]]
    mid.put(ring * np.exp(-t * 1.5), at, 0.34)
    t = times(3.5 * BEAT)
    grow = (t / t[-1]) ** 2.4 * np.minimum(1, (t[-1] - t) / 0.02)
    far.put(np.stack([shape(rng.standard_normal(len(t)), 700, 9500) for _ in range(2)]) * grow, at, 0.34)
    mid.put(np.sin(2 * np.pi * np.cumsum(110 + 660 * (t / t[-1]) ** 2.5) / RATE) * grow, at, 0.1)
    for n, step in enumerate((7, 3, 2, 0)):  # the music box, heard from the next room
        far.put(box(step), at + (1 + n / 2) * BEAT, 0.14 + 0.06 * n)


def pump(*stretches: range) -> np.ndarray:
    """Everything but the drums steps back on each beat."""
    gain = np.ones(int(LENGTH * RATE) + RATE)
    t = np.arange(len(gain)) / RATE
    inside = np.any([(t >= bars.start * BAR) & (t < bars.stop * BAR) for bars in stretches], axis=0)
    gain[inside] = 0.25 + 0.75 * np.clip((t[inside] % BEAT) / (BEAT * 0.62), 0, 1) ** 1.5
    return gain


def second(low: Bus, mid: Bus, far: Bus) -> None:
    for bar in range(CHANGE, END):
        at, n = bar * BAR, bar - CHANGE
        ground, over = GROUND[(n // 2) % 4]
        open_ = bar in OPEN  # wide, without the hammer
        if n % 2 == 0:
            mid.put(wide(over, min(2, END - bar) * BAR), at, 0.85 if not open_ else 1.0)
        for beat in range(4):
            if not open_:
                low.put(kick(1), at + beat * BEAT, 0.95)
                for off in (0.25, 0.5, 0.75):
                    low.put(sub(ground, S * 0.95), at + (beat + off) * BEAT, 0.42)
                    mid.put(growl(ground, S * 0.9), at + (beat + off) * BEAT, 0.3 if off == 0.5 else 0.2)
                mid.put(hat(0.07), at + (beat + 0.5) * BEAT, 0.85)
            elif beat % 2 == 0:
                low.put(kick(0.7), at + beat * BEAT, 0.8)
                low.put(sub(ground, BEAT * 1.8, 1.2), at + beat * BEAT, 0.4)
            for six in range(4):
                mid.put(hat(0.02), at + (beat + six / 4) * BEAT, (0.3, 0.2, 0.26, 0.2)[six], 0.3 if six % 2 else -0.3)
        for beat in (1, 3):
            low.put(snare(), at + beat * BEAT, 0.62 if not open_ else 0.34)
            far.put(clap(), at + beat * BEAT, 0.45)
        # the doll inside the doll
        size = (4, 4, 2, 2, 1, 1, 2, 2, 4, 4, 2, 2, 1, 1, 1)[n]
        for k in range(16 // size):
            step = DOLL[(k + (4 if size == 4 and n % 2 else 0)) % 8]
            bent = {0: -1, 3: 2}.get(step, step) if ground == -5 else step  # leaning on the chord that wants home
            loud = (0.62, 0.5, 0.4, 0.5)[k % 4] if size < 4 else 0.66
            far.put(box(bent), at + k * size * S, loud, 0.3 if k % 2 else -0.3)
            if size > 1:
                far.put(box(bent + 12, 0.7), at + k * size * S, loud * 0.35)
        if bar + 1 in (OPEN.start, OPEN.stop, END):
            for k in range(8):
                low.put(snare(), at + (2 + k / 4) * BEAT, 0.14 + 0.07 * k)
    far.put(crash(), CHANGE * BAR, 1.0)
    low.put(boom(2.0), CHANGE * BAR, 0.5)
    far.put(crash(), (CHANGE + 4) * BAR, 0.5)
    far.put(crash(), OPEN.start * BAR, 0.7)
    far.put(crash(), OPEN.stop * BAR, 0.9)


def last(low: Bus, mid: Bus, far: Bus) -> None:
    at = END * BAR
    low.put(kick(1), at, 1)
    low.put(boom(4.5), at, 0.95)
    far.put(crash(), at, 0.8)
    t = times(2.4)
    mid.put(chord(0, 2.4, False) * np.exp(-t * 1.6), at, 0.2)
    for step, octave in ((0, 2), (7, 2), (3, 3), (12, 3)):
        far.put(bell(note(step, octave), RING - 0.3), at, 0.4)
    far.put(box(12, 2.4), at, 0.5)


def whole() -> np.ndarray:
    low, mid, far = Bus(), Bus(), Bus()
    for part in (first, turn, second, last):
        part(low, mid, far)
    beat = pump(range(CHANGE, OPEN.start), range(OPEN.stop, END))
    sound = low.x * 0.62 + mid.x * beat * 1.25 + hall(far.x, 2.2, 0.34) * (0.4 + 0.6 * beat) * 1.15
    sound = sound + 0.9 * np.stack([shape(side, 1400) for side in sound])  # a phone's speaker has no bass: what matters sits higher
    # Both sides as loud as each other, so the change is one of colour and not of volume.
    t = np.arange(sound.shape[1]) / RATE
    level = lambda a, b: np.sqrt((sound[:, (t >= a * BAR) & (t < b * BAR)] ** 2).mean())
    one, two = level(WALL.stop, REST.start), level(CHANGE, OPEN.start)
    gain = np.where(t < CHANGE * BAR - 0.02, 0.17 / one, 0.17 / two)
    sound = np.tanh(np.stack([shape(side, 30) for side in sound * gain]) * 1.25) / 1.25
    sound = sound[:, : int(LENGTH * RATE)]
    t = t[: sound.shape[1]]
    return sound * np.clip((LENGTH - t) / 2.5, 0, 1) * 0.8 / np.abs(sound).max()


def main() -> None:
    sound = whole()
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "in.wav"
        with wave.open(str(source), "wb") as file:
            file.setnchannels(2)
            file.setsampwidth(2)
            file.setframerate(RATE)
            file.writeframes((sound.T * 32767).astype("<i2").tobytes())
        out = OUT / "two-sides.mp3"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), "-b:a", "128k", str(out)], check=True)
    print(f"{sound.shape[1] / RATE:.2f}s, the change at {CHANGE * BAR:.3f}, the end at {END * BAR:.3f}, {out.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
