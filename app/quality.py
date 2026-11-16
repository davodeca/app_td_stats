"""Input quality gate. Runs before anything is sent to a model.

A capture is rejected, with a message that says how to fix it, when:
    - its shortest edge is under 700px
    - it was taken with a camera (a photo of a screen, not a screenshot)
    - no tabular structure can be found in it at all
When it only *might* be a photo, the player is warned and allowed to continue.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()

MIN_EDGE = 700
# EXIF tags only a camera writes: ExposureTime, FNumber, ISOSpeedRatings, FocalLength.
CAMERA_EXIF_TAGS = (0x829A, 0x829D, 0x8827, 0x920A)
EXIF_IFD = 0x8769
# Share of horizontally adjacent pixels that are exactly equal. Screenshots are
# mostly flat colour (well above 0.5); sensor noise and moire push photos near 0.
PHOTO_FLAT_FRACTION = 0.10
ANALYSIS_WIDTH = 600

SCREENSHOT_FIX = "Use your phone's screenshot, not a photo of the screen."


class QualityRejected(Exception):
    """User-facing: `reason` says what is wrong, `fix` says exactly what to do."""

    def __init__(self, reason: str, fix: str):
        super().__init__(f"{reason} {fix}")
        self.reason, self.fix = reason, fix


@dataclass
class CheckedImage:
    image: Image.Image  # RGB, upright
    data: bytes  # bytes to store and to send to the model
    mime_type: str
    warnings: list[str] = field(default_factory=list)


def _taken_by_camera(image: Image.Image) -> bool:
    try:
        exif = image.getexif()
        detail = exif.get_ifd(EXIF_IFD)
    except Exception:  # malformed EXIF is not evidence of anything
        return False
    return any(tag in detail or tag in exif for tag in CAMERA_EXIF_TAGS)


def flat_fraction(image: Image.Image) -> float:
    gray = np.asarray(image.convert("L"), dtype=np.int16)
    return float(np.mean(gray[:, 1:] == gray[:, :-1]))


def looks_tabular(image: Image.Image) -> bool:
    """True when the image has at least three text lines split into aligned cells.

    Text shows up as rows dense with sharp horizontal brightness changes. A table
    (or a label/value list such as the Account Summary) has several such rows of
    similar height, each broken by at least one wide empty gap between cells.
    Photos, charts and blank images do not.
    """
    scale = ANALYSIS_WIDTH / image.width
    small = image.convert("L").resize(
        (ANALYSIS_WIDTH, max(1, round(image.height * scale))), Image.Resampling.BOX
    )
    gray = np.asarray(small, dtype=np.int16)
    edges = np.abs(np.diff(gray, axis=1)) > 30
    busy = edges.sum(axis=1) >= 4

    bands, start = [], None
    for y, on in enumerate(busy):
        if on and start is None:
            start = y
        elif not on and start is not None:
            bands.append((start, y))
            start = None
    if start is not None:
        bands.append((start, len(busy)))

    min_gap = max(8, ANALYSIS_WIDTH // 30)
    cell_rows = 0
    for top, bottom in bands:
        height = bottom - top
        if height < 5 or height > 60:
            continue
        columns = np.flatnonzero(edges[top:bottom].any(axis=0))
        if columns.size < 2:
            continue
        if np.max(np.diff(columns)) >= min_gap:
            cell_rows += 1
    return cell_rows >= 3


def check_image(data: bytes, label: str = "This image") -> CheckedImage:
    """Open, normalise and gate one uploaded image. Raises QualityRejected."""
    try:
        opened = Image.open(io.BytesIO(data))
        opened.load()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise QualityRejected(
            f"{label} could not be opened as an image.",
            "Upload a PNG, JPEG or HEIC screenshot.",
        ) from exc

    source_format = (opened.format or "").upper()
    camera = _taken_by_camera(opened)
    image = ImageOps.exif_transpose(opened).convert("RGB")

    if min(image.size) < MIN_EDGE:
        raise QualityRejected(
            f"{label} is {image.width}x{image.height}px; the shortest edge must be at least {MIN_EDGE}px "
            "for the numbers to be readable.",
            "Send the original full-size screenshot, not a cropped or compressed copy.",
        )
    if camera:
        raise QualityRejected(
            f"{label} was taken with a camera, so it is a photo of a screen rather than a screenshot.",
            SCREENSHOT_FIX,
        )
    if not looks_tabular(image):
        raise QualityRejected(
            f"{label} does not show a table.",
            "Capture the TradingView trading panel with the History tab (column headers visible) "
            "or the Account Summary on screen.",
        )

    warnings = []
    if flat_fraction(image) < PHOTO_FLAT_FRACTION:
        warnings.append(
            f"{label} looks like it may be a photo of a screen. It was accepted, but if numbers "
            f"come out wrong: {SCREENSHOT_FIX.lower()}"
        )

    if source_format in ("PNG", "JPEG"):
        mime = "image/png" if source_format == "PNG" else "image/jpeg"
        return CheckedImage(image, data, mime, warnings)
    # HEIC/HEIF (and anything else Pillow opened) is converted server-side.
    return CheckedImage(image, to_png(image), "image/png", warnings)


def to_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def second_pass_png(image: Image.Image, factor: float = 1.5, max_edge: int = 4000) -> bytes:
    """The second pass reads a resampled copy so the two readings are less correlated.

    Two identical requests at temperature 0 tend to repeat the same misread; a
    different pixel grid gives the second reading a real chance to disagree.
    """
    factor = min(factor, max_edge / max(image.size))
    if factor > 1.0:
        size = (round(image.width * factor), round(image.height * factor))
        image = image.resize(size, Image.Resampling.LANCZOS)
    return to_png(image)
