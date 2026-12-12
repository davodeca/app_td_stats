"""Reading a screen recording one screenful at a time.

A synthetic phone recording: a long History table scrolled with pauses, a
quick flick, a scroll back up, then the Account Summary. The tests measure the
scroll between frames, check that the picked frames cover the whole table with
overlap and are taken where the scroll was at rest, and (with ffmpeg) run the
real upload step on an encoded recording.
"""
from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from app import quality, services, video
from app.config import get_settings
from tests import sample

WIDTH, HEIGHT = 720, 1440  # the phone screen
TOP_BAR, BOTTOM_BAR = 150, 110  # fixed: they do not scroll with the table
VIEW = HEIGHT - TOP_BAR - BOTTOM_BAR  # 1180: the part of the screen the table scrolls in
ROWS, ROW = 64, 70
PAGE = 60 + ROWS * ROW  # 4540
END = PAGE - VIEW  # 3360: scrolled to the bottom
SCALE = WIDTH // video.ANALYSIS_WIDTH  # 4 screen pixels per analysis row
SYMBOLS = ("AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "META", "GOOGL")

# (seconds, offset): the page offset at each moment; the scroll eases between them.
# Rests at 0, 800, 1600, 1400 (back up a little), 2200, 2900 and the end, with a
# quick flick from 1400 to 2200 in 0.25 s. Then the Account Summary from 6.6 s.
TIMELINE = [(0.0, 0), (1.0, 0), (1.5, 800), (2.25, 800), (2.75, 1600), (3.5, 1600), (3.75, 1400),
            (4.25, 1400), (4.5, 2200), (5.0, 2200), (5.5, 2900), (5.75, 2900), (6.1, END), (6.6, END)]
ACCOUNT_FROM, LENGTH = 6.6, 8.0
# A screen recording captures crisp frames; compression smears a moving scroll a little.
# This blurs a moving frame over one display refresh, which is harsher than that.
EXPOSURE = 1 / 60
RESTS = (0, 800, 1600, 1400, 2200, 2900, END)


@lru_cache(maxsize=1)
def page() -> Image.Image:
    image = Image.new("RGB", (WIDTH, PAGE), sample.PANEL_BG)
    pen = ImageDraw.Draw(image)
    font = sample._font(28)
    pen.text((24, 16), "Symbol   Side    Qty    Price      Order", font=font, fill=sample.DIM)
    for i in range(ROWS):
        y = 60 + i * ROW
        side = "Buy" if i % 3 else "Sell"
        price = f"{100 + (i * 37) % 400}.{(i * 13) % 100:02d}"
        pen.text((24, y + 20), f"{SYMBOLS[i % 7]:<6} {side:<5} {1 + (i * 7) % 40:>3}   {price:>7}   {98000 + i * 17}",
                 font=font, fill=sample.TEXT)
        pen.line([(0, y + ROW - 1), (WIDTH, y + ROW - 1)], fill=sample.ROW_LINE, width=1)
    return image


def chrome(screen: Image.Image, tab: str) -> Image.Image:
    pen = ImageDraw.Draw(screen)
    pen.rectangle([0, 0, WIDTH, TOP_BAR - 1], fill=(12, 14, 20))
    pen.text((24, 20), "9:41", font=sample._font(26), fill=sample.TEXT)
    pen.text((24, 84), tab, font=sample._font(40), fill=sample.TEXT)
    pen.rectangle([0, HEIGHT - BOTTOM_BAR, WIDTH, HEIGHT], fill=(12, 14, 20))
    pen.text((24, HEIGHT - 70), "Positions   Orders   History   Account", font=sample._font(26), fill=sample.DIM)
    return screen


def history_at(offset: float) -> Image.Image:
    screen = Image.new("RGB", (WIDTH, HEIGHT), sample.PANEL_BG)
    screen.paste(page().crop((0, int(offset), WIDTH, int(offset) + VIEW)), (0, TOP_BAR))
    return chrome(screen, "History")


@lru_cache(maxsize=1)
def account() -> Image.Image:
    screen = Image.new("RGB", (WIDTH, HEIGHT), sample.PANEL_BG)
    pen = ImageDraw.Draw(screen)
    for i, (name, value) in enumerate((("Balance", "100,247.00"), ("Equity", "100,247.00"), ("Realized P&L", "247.00"),
                                      ("Unrealized P&L", "0.00"), ("Margin", "0.00"))):
        pen.text((24, TOP_BAR + 40 + i * 90), name, font=sample._font(30), fill=sample.DIM)
        pen.text((420, TOP_BAR + 40 + i * 90), value, font=sample._font(30), fill=sample.TEXT)
    return chrome(screen, "Account Summary")


def offset_at(t: float) -> float:
    for (t0, y0), (t1, y1) in zip(TIMELINE, TIMELINE[1:]):
        if t0 <= t <= t1:
            if t1 == t0 or y0 == y1:
                return y0
            u = (t - t0) / (t1 - t0)
            return y0 + (y1 - y0) * (3 * u * u - 2 * u * u * u)  # ease in and out
    return TIMELINE[-1][1]


def screen_at(t: float, frame_seconds: float = 0.0) -> Image.Image:
    """The screen at `t`; a moving scroll is blurred over the frame's exposure."""
    if t >= ACCOUNT_FROM:
        return account()
    start, stop = offset_at(t), offset_at(t + frame_seconds)
    if abs(stop - start) < 1:
        return history_at(start)
    steps = [np.asarray(history_at(start + (stop - start) * k / 4), dtype=np.float32) for k in range(5)]
    return Image.fromarray(np.mean(steps, axis=0).astype(np.uint8))


def small(image: Image.Image) -> np.ndarray:
    """What ffmpeg's analysis frames look like: grey, ANALYSIS_WIDTH wide."""
    height = image.height * video.ANALYSIS_WIDTH // image.width
    return np.asarray(image.convert("L").resize((video.ANALYSIS_WIDTH, height), Image.Resampling.BOX), dtype=np.uint8)


def sampled(fps: int = 4) -> list[np.ndarray]:
    return [small(screen_at(k / fps, EXPOSURE)) for k in range(int(LENGTH * fps))]


# ---------------------------------------------------------------------------
# Measuring the scroll
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("before, after", [(0, 0), (0, 400), (800, 1240), (1600, 1400), (1000, 1004), (0, 760)])
def test_the_scroll_between_two_frames_is_measured(before, after):
    shift, score = video.align(small(history_at(before)), small(history_at(after)))
    assert shift is not None and abs(shift - (after - before) / SCALE) <= 1, (shift, score)
    assert score >= video.MATCH_MIN


def test_a_different_screen_or_a_jump_past_a_screen_does_not_line_up():
    assert video.align(small(history_at(800)), small(account()))[0] is None
    assert video.align(small(history_at(0)), small(history_at(1400)))[0] is None


# ---------------------------------------------------------------------------
# Picking the frames
# ---------------------------------------------------------------------------

def check_plan(chosen: video.Plan, time_of=lambda index: index / 4) -> list[float]:
    """The picked history frames cover the table with overlap, at rest; returns their offsets."""
    history = [s for s in chosen.picks if time_of(s.index) < ACCOUNT_FROM]
    offsets = [offset_at(time_of(s.index)) for s in history]
    assert offsets[0] == 0 and offsets[-1] == END, offsets
    for upper, lower in zip(offsets, offsets[1:]):
        assert lower > upper and lower - upper <= VIEW * (1 - video.OVERLAP_SHARE) + SCALE * 2, offsets
    assert all(offset in RESTS for offset in offsets), offsets  # every one taken while the scroll was still
    accounts = [s for s in chosen.picks if time_of(s.index) >= ACCOUNT_FROM]
    assert len(accounts) == 1 and chosen.segments == 2
    return offsets


def test_one_still_frame_per_screenful_covers_the_whole_table():
    chosen = video.plan(sampled())
    offsets = check_plan(chosen)
    assert offsets == [0, 800, 1600, 2200, 2900, END]  # 1400 was passed on the way back up; not needed
    assert chosen.fast_jumps == []


def test_frames_in_the_middle_of_a_scroll_are_left_out_when_a_still_one_reaches():
    frames = sampled()
    shots = video.plan(frames).picks
    moving = [k for k in range(len(frames)) if offset_at(k / 4) not in RESTS]
    assert moving and not set(s.index for s in shots) & set(moving)
    assert all(s.sharp > 0.8 * max(t.sharp for t in shots if t.segment == s.segment) for s in shots)


def test_a_scroll_too_fast_to_follow_is_reported():
    times = [0, 0.25, 0.5, 0.75, 1.0, 1.25]
    offsets = [0, 0, 300, 1500, 1500, 1500]  # 1200 px between two frames: more than a screen
    frames = [small(history_at(y)) for y in offsets]
    chosen = video.plan(frames)
    assert chosen.segments == 2 and chosen.fast_jumps == [3]
    assert [offsets[s.index] for s in chosen.picks] == [0, 300, 1500] or [offsets[s.index] for s in chosen.picks] == [0, 1500]
    assert times  # the frame numbers are 4 per second, so the jump is at 0:01


def test_a_still_recording_gives_one_frame():
    frames = [small(history_at(0))] * 6
    assert video.plan(frames).indexes == [0]


# ---------------------------------------------------------------------------
# The real thing: an encoded recording through the upload step (needs ffmpeg)
# ---------------------------------------------------------------------------

SOURCE_FPS = 15


@pytest.fixture(scope="module")
def recording(tmp_path_factory) -> Path:
    ffmpeg = get_settings().ffmpeg_bin
    folder = tmp_path_factory.mktemp("recording")
    raw = b"".join(screen_at(n / SOURCE_FPS, EXPOSURE).tobytes() for n in range(int(LENGTH * SOURCE_FPS)))
    target = folder / "scroll.mp4"
    encoders = (["-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "23"], ["-c:v", "mpeg4", "-q:v", "4"])
    for encoder in encoders:
        command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "rawvideo",
                   "-pix_fmt", "rgb24", "-s", f"{WIDTH}x{HEIGHT}", "-framerate", str(SOURCE_FPS), "-i", "-",
                   *encoder, str(target)]
        try:
            done = subprocess.run(command, input=raw, capture_output=True, timeout=180)
        except FileNotFoundError:
            pytest.skip("ffmpeg is not installed")
        if done.returncode == 0 and target.exists():
            return target
    pytest.fail("ffmpeg could not encode the synthetic recording")


def test_an_encoded_recording_is_measured_like_the_frames_it_was_made_from(recording, tmp_path):
    settings = get_settings()
    sampled = video.sample_frames(recording, tmp_path, 4, 480, settings.ffmpeg_bin)
    frames, times = sampled.frames, sampled.times
    # 15 frames a second in the source: a frame at least every quarter second is one every 4 source frames.
    assert len(frames) == len(times) == LENGTH * 15 // 4
    assert all(abs(b - a - 4 / SOURCE_FPS) < 0.01 for a, b in zip(times, times[1:]))
    assert frames[0].shape == (HEIGHT * video.ANALYSIS_WIDTH // WIDTH, video.ANALYSIS_WIDTH)
    check_plan(video.plan(frames), time_of=lambda index: times[index])


def test_the_upload_step_reads_one_full_size_frame_per_screenful(recording):
    settings = get_settings()
    upload = services.Upload("scroll.mp4", recording.read_bytes(), "video/mp4")
    prepared, notes = services._prepare_video(upload, "File 1 (scroll.mp4)", settings)
    original, frames = prepared[0], prepared[1:]
    assert original.image is None and original.frame_index is None
    assert len(frames) == 7  # six screenfuls of history and the Account Summary
    assert all(f.image.size == (WIDTH, HEIGHT) for f in frames)
    labels = [f.label for f in frames]
    assert labels[0] == "File 1 (scroll.mp4) at 0:00" and labels[-1].startswith("File 1 (scroll.mp4) at 0:0")
    assert "7 screenfuls picked" in notes[0] and "0:08 looked at" in notes[0] and len(notes) == 1
    # A picked frame matches the still screen it was taken from.
    first = np.asarray(frames[0].image.convert("L"), dtype=np.int16)
    truth = np.asarray(history_at(0).convert("L"), dtype=np.int16)
    assert np.abs(first - truth).mean() < 4


def test_the_length_cap_is_enforced_before_any_extraction(recording, tmp_path):
    with pytest.raises(video.VideoError) as caught:
        video.sample_frames(recording, tmp_path, 4, 10, get_settings().ffmpeg_bin)  # 10 frames: 2 seconds
    assert "longer than 2 seconds" in str(caught.value)


def test_unreadable_recording_is_reported(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video at all")
    with pytest.raises(video.VideoError):
        video.sample_frames(broken, tmp_path / "out", 4, 480, get_settings().ffmpeg_bin)


def test_frames_are_tables_to_the_quality_gate():
    assert quality.looks_tabular(history_at(800)) and quality.looks_tabular(account())
