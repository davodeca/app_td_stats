"""Screen recordings: read a scrolling table one screenful at a time.

1. ffmpeg samples the recording about VIDEO_FPS times a second as small grey
   frames, noting each frame's timestamp: quick, and little memory even for two
   minutes.
2. Each frame is aligned with the one before it to measure how far the page
   scrolled. A frame that lines up with nothing before it (a new screen, or a
   scroll too fast to follow) starts a new segment.
3. In each segment, frames are picked so that together they show the whole
   scrolled page, each overlapping the one before by about a quarter of the
   visible table (so a row cut at the edge of one is whole in the next), and
   preferring frames where the scroll was at rest, whose text is sharp.
4. Only the picked frames are taken from the recording at full resolution.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

# Frames are measured at this width (grey). A 1170-pixel-wide phone recording
# becomes about 180 x 390, which is plenty to see text rows move.
ANALYSIS_WIDTH = 180
# Two frames line up only if at least this share of the frame is in common.
MIN_COMMON_SHARE = 0.3
# Picked frames show this share of the visible table twice (top of the next =
# bottom of the one before), so no row is only ever seen cut in half.
OVERLAP_SHARE = 0.25
# Frames are compared after a vertical blur over this many rows; if they do not line
# up, again after a heavier one (a frame smeared mid-scroll against a sharp one).
SMOOTH_ROWS = (3, 9)
# Two frames line up when, over the rows that changed, their normalised correlation
# at the best shift is at least MATCH_MIN and beats any other shift by MATCH_LEAD.
# Measured on the synthetic recordings in tests/test_video.py: the true shift scores
# 0.96 or more; the best wrong shift of the same table, 0.75 at most (table rows look
# alike); a different screen, about 0.25.
MATCH_MIN = 0.88
MATCH_LEAD = 0.05
DISTINCT_ROWS = 4
# Fewer changed rows than this in common is too little to judge.
MIN_COMPARED_ROWS = 20
# A row whose grey levels changed by less than this did not move.
STILL_ROW_MAX = 3.0
# The scroll counts as at rest when it moved at most this many analysis pixels.
AT_REST = 1
# Shifts worth checking exactly, from the correlation peaks.
CANDIDATES = 6
# Segments shorter than this are transitions (an animation between tabs).
MIN_SEGMENT_FRAMES = 2
# A frame that lines up nowhere but is still this alike to the one before is the
# same kind of table: the scroll was too fast to follow.
SAME_KIND = 0.5


class VideoError(Exception):
    """User-facing problem with an uploaded recording."""


def _run(command: list[str], timeout: int) -> subprocess.CompletedProcess:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        return subprocess.run(command, capture_output=True, timeout=timeout, creationflags=flags)
    except FileNotFoundError as exc:
        raise VideoError("ffmpeg is not installed on the server, so recordings cannot be read.") from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoError("The recording took too long to process. Upload a shorter one.") from exc


@dataclass
class Sampled:
    frames: list[np.ndarray]  # small grey frames, in order
    times: list[float]  # each frame's own timestamp in the recording, in seconds

    @property
    def seconds(self) -> float:
        return self.times[-1] - self.times[0] if self.times else 0.0


def sample_frames(video: Path, out_dir: Path, fps: int, max_frames: int, ffmpeg_bin: str) -> Sampled:
    """About `fps` frames per second of the recording, as small grey frames, with the
    exact timestamp of each, so `frame_at` can take the very same frame at full size.

    Asks ffmpeg for one frame more than the cap: if that extra frame appears the
    recording is too long, and we stop before any model call is made.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    every = 1 / fps
    picker = f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{every:.6f})'"
    command = [
        ffmpeg_bin, "-hide_banner", "-nostats", "-loglevel", "info", "-nostdin", "-y", "-i", str(video),
        "-vf", f"{picker},showinfo,scale={ANALYSIS_WIDTH}:-2:flags=area,format=gray",
        "-fps_mode", "passthrough", "-frames:v", str(max_frames + 1), str(out_dir / "a_%05d.png"),
    ]
    result = _run(command, timeout=300)
    paths = sorted(out_dir.glob("a_*.png"))
    log = result.stderr.decode("utf-8", "replace")
    times = [float(t) for t in _PTS_TIME.findall(log)]
    if result.returncode != 0 or not paths or len(times) < len(paths):
        raise VideoError("The recording could not be read. Upload an MP4 or MOV screen recording.")
    if len(paths) > max_frames:
        raise VideoError(
            f"The recording is longer than {max_frames // fps} seconds. Upload a shorter recording, "
            "or screenshots instead."
        )
    frames = []
    for path in paths:
        with Image.open(path) as image:
            frames.append(np.asarray(image.convert("L"), dtype=np.uint8))
        path.unlink()
    return Sampled(frames, times[:len(frames)])


_PTS_TIME = re.compile(r"pts_time:\s*(-?[0-9.]+)")


def frame_at(video: Path, seconds: float, out: Path, ffmpeg_bin: str) -> Path:
    """The frame whose timestamp is `seconds` (as `sample_frames` gave it), at full size."""
    command = [
        ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        # A timestamp as the file has it (not counted from the file's start time), a hair
        # early so the rounding of the printed time cannot skip past the frame.
        "-seek_timestamp", "1", "-ss", f"{max(0.0, seconds - 0.0005):.4f}", "-i", str(video),
        "-frames:v", "1", str(out),
    ]
    result = _run(command, timeout=120)
    if result.returncode != 0 or not out.exists():
        raise VideoError("A frame could not be taken from the recording. Upload an MP4 or MOV screen recording.")
    return out


# ---------------------------------------------------------------------------
# Measuring the scroll
# ---------------------------------------------------------------------------

def _unchanged_rows(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Rows that are the same in both frames: bars that do not scroll, and blank lines.
    Neither tells where the table went, so they are left out of the comparison."""
    return np.abs(a.astype(np.int16) - b.astype(np.int16)).mean(axis=1) < STILL_ROW_MAX


def _smooth(frame: np.ndarray, rows: int) -> np.ndarray:
    """A vertical blur over `rows` rows, so a row that moved by part of an analysis row,
    or was smeared by the video codec while moving, still lines up."""
    f = frame.astype(np.float32)
    padded = np.pad(f, ((rows // 2, rows // 2), (0, 0)), mode="edge")
    total = np.cumsum(np.vstack([np.zeros((1, f.shape[1]), np.float32), padded]), axis=0)
    return (total[rows:] - total[:-rows]) / rows


def _likeness(a: np.ndarray, b: np.ndarray, shift: int, unchanged: np.ndarray) -> float:
    """Normalised correlation between `a` and `b` scrolled up by `shift` rows, over the
    rows that changed: 1.0 is a perfect match, around 0 nothing in common."""
    height = a.shape[0]
    if shift >= 0:
        top, bottom, skip = a[shift:], b[:height - shift], unchanged[shift:] | unchanged[:height - shift]
    else:
        top, bottom, skip = a[:height + shift], b[-shift:], unchanged[:height + shift] | unchanged[-shift:]
    if (~skip).sum() < MIN_COMPARED_ROWS:
        return -1.0  # too little left to judge
    x, y = top[~skip], bottom[~skip]
    x, y = x - x.mean(), y - y.mean()
    spread = float(np.sqrt((x * x).sum() * (y * y).sum()))
    return float((x * y).sum()) / spread if spread else -1.0


def _candidate_shifts(a: np.ndarray, b: np.ndarray, limit: int) -> list[int]:
    """Shifts where the columns of the two frames correlate best (FFT cross-correlation)."""
    height = a.shape[0]
    size = 1 << (2 * height - 1).bit_length()
    fa = np.fft.rfft(a - a.mean(axis=0), size, axis=0)
    fb = np.fft.rfft(b - b.mean(axis=0), size, axis=0)
    corr = np.fft.irfft((fa * np.conj(fb)).sum(axis=1), size)
    shifts = np.arange(-limit, limit + 1)
    values = corr[shifts % size] / (height - np.abs(shifts))
    peaks = [i for i in range(len(values))
             if (i == 0 or values[i] >= values[i - 1]) and (i == len(values) - 1 or values[i] >= values[i + 1])]
    peaks.sort(key=lambda i: values[i], reverse=True)
    return [int(shifts[i]) for i in peaks[:CANDIDATES]]


def align(a: np.ndarray, b: np.ndarray) -> tuple[int | None, float]:
    """How many rows the page scrolled from frame `a` to frame `b` (positive: further
    down the page), and how alike they are there. None when the frames do not line up."""
    height = a.shape[0]
    unchanged = _unchanged_rows(a, b)
    if unchanged.mean() > 0.97:
        return 0, 1.0  # the same screen
    limit = int(height * (1 - MIN_COMMON_SHARE))
    likeness = -1.0
    for rows in SMOOTH_ROWS:  # a frame smeared mid-scroll lines up once both are blurred alike
        sa, sb = _smooth(a, rows), _smooth(b, rows)
        # Unchanged rows take no part in the correlation either: they are set to their column's mean.
        ma, mb = sa.copy(), sb.copy()
        ma[unchanged], mb[unchanged] = sa.mean(axis=0), sb.mean(axis=0)
        scores: dict[int, float] = {}
        for shift in _candidate_shifts(ma, mb, limit):
            for nearby in (shift - 1, shift, shift + 1):  # the correlation peak can be off by one
                if nearby != 0 and abs(nearby) <= limit and nearby not in scores:
                    scores[nearby] = _likeness(sa, sb, nearby, unchanged)
        if not scores:
            continue
        best = max(scores, key=scores.get)
        likeness = max(likeness, scores[best])
        rivals = [v for shift, v in scores.items() if abs(shift - best) > DISTINCT_ROWS]
        if scores[best] >= MATCH_MIN and not (rivals and max(rivals) > scores[best] - MATCH_LEAD):
            return best, scores[best]
    return None, likeness


def sharpness(frame: np.ndarray) -> float:
    """Variance of the Laplacian: high for crisp text, low for a blurred, moving frame."""
    f = frame.astype(np.float32)
    lap = f[1:-1, 1:-1] * 4 - f[:-2, 1:-1] - f[2:, 1:-1] - f[1:-1, :-2] - f[1:-1, 2:]
    return float(lap.var())


# ---------------------------------------------------------------------------
# Picking the frames
# ---------------------------------------------------------------------------

@dataclass
class Shot:
    index: int  # sampled frame number
    segment: int
    offset: int  # how far down the page, in analysis rows, within its segment
    motion: int  # largest scroll to or from a neighbouring frame, in analysis rows
    sharp: float


@dataclass
class Plan:
    picks: list[Shot]
    sampled: int
    segments: int
    fast_jumps: list[int] = field(default_factory=list)  # frame numbers where a scroll went too fast to follow

    @property
    def indexes(self) -> list[int]:
        return [shot.index for shot in self.picks]


def _visible_rows(frames: list[np.ndarray], placed: dict[int, tuple[int, int]], seg: list[int]) -> int:
    """Rows of the screen that scroll (the table), leaving out bars that stay put."""
    height = frames[0].shape[0]
    pairs = [(a, b) for a, b in zip(seg, seg[1:]) if abs(placed[b][1] - placed[a][1]) > AT_REST * 2]
    if not pairs:
        return height
    still_votes = np.zeros(height)
    for a, b in pairs:
        still_votes += _unchanged_rows(frames[a], frames[b])
    fixed = still_votes >= 0.8 * len(pairs)
    return max(int(height * MIN_COMMON_SHARE), int(height - fixed.sum()))


def _pick(shots: list[Shot], visible: int) -> list[Shot]:
    """Fewest frames that cover the segment's page with the overlap, at rest where possible."""
    step = max(1, int(visible * (1 - OVERLAP_SHARE)))
    tolerance = max(1, visible // 50)
    by_offset = sorted(shots, key=lambda s: s.offset)
    top, bottom = by_offset[0].offset, by_offset[-1].offset

    def best(group: list[Shot]) -> Shot:
        return min(group, key=lambda s: (s.motion > AT_REST, s.motion, -s.sharp, s.index))

    picks = [best([s for s in by_offset if s.offset <= top + tolerance])]
    while picks[-1].offset < bottom - tolerance:
        here = picks[-1].offset
        reach = [s for s in by_offset if here < s.offset <= here + step]
        if not reach:  # cannot happen inside a segment (each frame lines up with the one before)
            reach = [min((s for s in by_offset if s.offset > here), key=lambda s: s.offset)]
        ends = [s for s in reach if s.offset >= bottom - tolerance]
        far = [s for s in reach if s.offset >= here + step // 2]
        picks.append(best(ends or far or [max(reach, key=lambda s: s.offset)]))
    return picks


def plan(frames: list[np.ndarray]) -> Plan:
    """Which sampled frames to read, from first to last."""
    count = len(frames)
    placed: dict[int, tuple[int, int]] = {0: (0, 0)}  # frame -> (segment, offset)
    speed_in: dict[int, float] = {0: 0.0}  # rows per sampled frame, arriving at this frame
    speed_out: dict[int, float] = {}
    fast_jumps: list[int] = []
    segment = 0
    for index in range(1, count):
        likeness = -1.0
        for back in (1, 2):  # a frame smeared by the codec mid-scroll can be stepped over
            before = index - back
            if before < 0 or before not in placed:
                continue
            shift, likeness_here = align(frames[before], frames[index])
            likeness = max(likeness, likeness_here)
            if shift is not None:
                seg, offset = placed[before]
                placed[index] = (seg, offset + shift)
                speed_in[index] = abs(shift) / back
                speed_out[before] = max(speed_out.get(before, 0.0), abs(shift) / back)
                break
        else:
            segment += 1
            placed[index] = (segment, 0)
            speed_in[index] = 0.0
            # Still a table much like the one before, yet it lines up nowhere: the page
            # moved more than a screen between two frames, and rows may have flown past.
            if likeness >= SAME_KIND:
                fast_jumps.append(index)

    members: dict[int, list[int]] = {}
    for index, (seg, _) in placed.items():
        members.setdefault(seg, []).append(index)
    kept = [m for m in members.values() if len(m) >= MIN_SEGMENT_FRAMES] or [max(members.values(), key=len)]
    picks: list[Shot] = []
    for number, seg in enumerate(sorted(kept, key=min)):
        shots = [Shot(index, number, placed[index][1], round(max(speed_in[index], speed_out.get(index, 0.0))),
                      sharpness(frames[index])) for index in seg]
        picks.extend(sorted(_pick(shots, _visible_rows(frames, placed, seg)), key=lambda s: s.offset))
    jumps = [j for j in fast_jumps if any(j in m for m in kept)]
    return Plan(picks, count, len(kept), jumps)
