"""Screen recordings: sample frames with ffmpeg, drop near-duplicates by perceptual hash."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

# The hash grid is taller than it is wide because the motion that matters is a
# vertical scroll. Each cell is compared with its right and lower neighbour
# (a difference hash in both directions).
HASH_WIDTH, HASH_HEIGHT = 24, 96
HASH_BITS = 2 * HASH_WIDTH * HASH_HEIGHT
# A neighbour must be brighter by more than this to set a bit, so video
# compression noise in flat areas cannot flip bits.
HASH_MARGIN = 6
# Frames closer than this to the last kept frame are duplicates. Tuned in
# tests/test_video.py: a static screen re-encoded by ffmpeg stays far below it,
# a scroll of a single table row lands well above it.
DUPLICATE_MAX_DISTANCE = round(HASH_BITS * 0.012)


class VideoError(Exception):
    """User-facing problem with an uploaded recording."""


def sample_frames(video: Path, out_dir: Path, fps: int, max_frames: int, ffmpeg_bin: str) -> list[Path]:
    """Write sampled frames as PNG files and return them in order.

    Asks ffmpeg for one frame more than the cap: if that extra frame appears the
    recording is too long, and we stop before any model call is made.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-i", str(video), "-vf", f"fps={fps}", "-frames:v", str(max_frames + 1),
        str(out_dir / "frame_%04d.png"),
    ]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run(command, capture_output=True, timeout=240, creationflags=flags)
    except FileNotFoundError as exc:
        raise VideoError("ffmpeg is not installed on the server, so recordings cannot be read.") from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoError("The recording took too long to process. Upload a shorter one.") from exc
    frames = sorted(out_dir.glob("frame_*.png"))
    if result.returncode != 0 or not frames:
        raise VideoError("The recording could not be read. Upload an MP4 or MOV screen recording.")
    if len(frames) > max_frames:
        seconds = max_frames // fps
        raise VideoError(
            f"The recording is longer than {seconds} seconds ({max_frames} frames at {fps} per second). "
            "Upload a shorter recording, or screenshots instead."
        )
    return frames


def frame_hash(image: Image.Image) -> np.ndarray:
    small = image.convert("L").resize((HASH_WIDTH + 1, HASH_HEIGHT + 1), Image.Resampling.BOX)
    gray = np.asarray(small, dtype=np.int16)
    right = (gray[:-1, 1:] - gray[:-1, :-1]) > HASH_MARGIN
    down = (gray[1:, :-1] - gray[:-1, :-1]) > HASH_MARGIN
    return np.concatenate([right.ravel(), down.ravel()])


def hash_distance(a: np.ndarray, b: np.ndarray) -> int:
    return int(np.count_nonzero(a != b))


def unique_frame_indexes(hashes: list[np.ndarray], max_distance: int = DUPLICATE_MAX_DISTANCE) -> list[int]:
    """Indexes of frames to keep. Each frame is compared with the last *kept*
    frame, so a slow scroll still registers once it has moved far enough."""
    kept: list[int] = []
    for index, current in enumerate(hashes):
        if not kept or hash_distance(hashes[kept[-1]], current) > max_distance:
            kept.append(index)
    return kept
