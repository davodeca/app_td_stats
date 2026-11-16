"""Frame sampling and perceptual-hash deduplication on a short synthetic recording.

The recording is built here with ffmpeg: the History tab held still for two
seconds, scrolled down by exactly one row, held, scrolled one more row, held.
Sampling at 2 frames per second gives about twelve frames showing three
distinct screens.
"""
from __future__ import annotations

import subprocess
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

from app import video
from app.config import get_settings
from tests import sample

MONDAY = date(2026, 11, 9)
SECONDS_PER_SCREEN = 2
SOURCE_FPS = 10


@pytest.fixture(scope="module")
def recording(tmp_path_factory) -> Path:
    ffmpeg = get_settings().ffmpeg_bin
    folder = tmp_path_factory.mktemp("recording")
    orders = sample.DAVID_ORDERS
    screens = [orders[0:5], orders[1:6], orders[2:7]]  # each one row further down
    number = 0
    for visible in screens:
        frame = sample.render_history(visible, MONDAY)
        for _ in range(SECONDS_PER_SCREEN * SOURCE_FPS):
            frame.save(folder / f"src_{number:03d}.png")
            number += 1
    target = folder / "scroll.mp4"
    encoders = (["-c:v", "libx264", "-pix_fmt", "yuv420p"], ["-c:v", "mpeg4", "-q:v", "4"])
    for encoder in encoders:
        command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                   "-framerate", str(SOURCE_FPS), "-i", str(folder / "src_%03d.png"), *encoder, str(target)]
        try:
            done = subprocess.run(command, capture_output=True, timeout=120)
        except FileNotFoundError:
            pytest.skip("ffmpeg is not installed")
        if done.returncode == 0 and target.exists():
            return target
    pytest.fail("ffmpeg could not encode the synthetic recording")


@pytest.fixture(scope="module")
def sampled(recording, tmp_path_factory) -> list[Path]:
    settings = get_settings()
    return video.sample_frames(recording, tmp_path_factory.mktemp("frames"), 2, 120, settings.ffmpeg_bin)


def hashes_of(paths):
    result = []
    for path in paths:
        with Image.open(path) as frame:
            result.append(video.frame_hash(frame))
    return result


def test_sampling_is_two_frames_per_second(sampled):
    expected = 3 * SECONDS_PER_SCREEN * 2
    assert expected - 1 <= len(sampled) <= expected + 1


def test_near_duplicate_frames_collapse_to_one_per_screen(sampled):
    kept = video.unique_frame_indexes(hashes_of(sampled))
    assert len(kept) == 3  # three scroll positions, each kept exactly once
    assert kept[0] == 0


def test_threshold_separates_compression_noise_from_a_one_row_scroll(sampled):
    hashes = hashes_of(sampled)
    kept = video.unique_frame_indexes(hashes)
    same_screen, next_screen = [], []
    for position, index in enumerate(kept):
        end = kept[position + 1] if position + 1 < len(kept) else len(hashes)
        same_screen += [video.difference_share(hashes[index], hashes[j]) for j in range(index + 1, end)]
        if position + 1 < len(kept):
            next_screen.append(video.difference_share(hashes[index], hashes[kept[position + 1]]))
    assert len(same_screen) >= 6 and len(next_screen) == 2
    # A still screen re-encoded by the video codec stays far under the threshold ...
    assert max(same_screen) < video.DUPLICATE_MAX_SHARE / 4
    # ... and a scroll of a single row clears it by more than a factor of two.
    assert min(next_screen) > 2 * video.DUPLICATE_MAX_SHARE


def test_frame_cap_is_enforced_before_any_extraction(recording, tmp_path):
    with pytest.raises(video.VideoError) as caught:
        video.sample_frames(recording, tmp_path, 2, 5, get_settings().ffmpeg_bin)
    assert "shorter recording" in str(caught.value)


def test_unreadable_recording_is_reported(tmp_path):
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video at all")
    with pytest.raises(video.VideoError):
        video.sample_frames(broken, tmp_path / "out", 2, 120, get_settings().ffmpeg_bin)
