"""Input quality gate. Runs before anything is sent to a model.

A capture is rejected, with a message that says how to fix it, when:
    - it is too small for its figures to be read at all
    - it was taken with a camera (a photo of a screen, not a screenshot)
    - it is one flat colour: nothing is on it
Anything else goes to the readers, which say what it is: an order list, the Balance
History, a chart. A chart has no table on it, and a crop of one order card is a few
hundred pixels tall, so neither is a reason to refuse a picture. When it only *might*
be a photo, or was shrunk on the way, the player is warned and allowed to continue.
"""
from __future__ import annotations

import io
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener

register_heif_opener()

MIN_EDGE = 200  # below this there is no reading it: an icon, a thumbnail
MIN_LONG_EDGE = 480
SMALL_WIDTH = 700  # a phone screenshot narrower than this was shrunk (a chat app does it): warn
SMALL_WIDE = (1000, 700)  # the same for a wide one, a computer's screen: narrower and lower than this
MAX_PIXELS = 60_000_000  # more than this is no screenshot, and would not fit in the server's memory
BLANK_SPREAD = 2.0  # standard deviation of the brightness of a picture with nothing on it
# EXIF tags only a camera writes: ExposureTime, FNumber, ISOSpeedRatings, FocalLength.
CAMERA_EXIF_TAGS = (0x829A, 0x829D, 0x8827, 0x920A)
EXIF_IFD = 0x8769
ORIENTATION = 0x0112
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


def _middle(image: Image.Image, edge: int = 2000) -> Image.Image:
    """The middle of a large picture: enough to judge it by, at a fixed cost in memory."""
    if max(image.size) <= edge:
        return image
    left, top = max(0, (image.width - edge) // 2), max(0, (image.height - edge) // 2)
    return image.crop((left, top, min(image.width, left + edge), min(image.height, top + edge)))


def flat_fraction(image: Image.Image) -> float:
    gray = np.asarray(_middle(image).convert("L"), dtype=np.int16)
    return float(np.mean(gray[:, 1:] == gray[:, :-1]))


def is_blank(image: Image.Image) -> bool:
    small = image.convert("L").resize((min(image.width, 400), min(image.height, 400)))
    return float(np.asarray(small, dtype=np.float32).std()) < BLANK_SPREAD


def too_small(size: tuple[int, int]) -> bool:
    return min(size) < MIN_EDGE or max(size) < MIN_LONG_EDGE


def looks_tabular(image: Image.Image) -> bool:
    """True when the image has at least three text lines split into aligned cells. Used to pick
    the frames of a screen recording that are worth reading; a picture is never refused for it.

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
    unreadable = QualityRejected(f"{label} could not be opened as an image.", "Send it as a normal screenshot.")
    try:
        opened = Image.open(io.BytesIO(data))
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise unreadable from exc
    except Image.DecompressionBombError as exc:
        raise QualityRejected(f"{label} is far larger than a screenshot.", "Send a normal screenshot.") from exc
    if opened.width * opened.height > MAX_PIXELS:
        raise QualityRejected(
            f"{label} is {opened.width}x{opened.height}px, far larger than a screenshot.",
            "Send a normal screenshot, or a long one in parts.",
        )
    # Read from the file's header: a camera's picture is refused before it is unpacked.
    if _taken_by_camera(opened):
        raise QualityRejected(
            f"{label} was taken with a camera, so it is a photo of a screen rather than a screenshot.",
            SCREENSHOT_FIX,
        )
    source_format = (opened.format or "").upper()
    try:
        opened.load()
        turned = opened.getexif().get(ORIENTATION, 1) not in (0, 1)
        image = ImageOps.exif_transpose(opened).convert("RGB")
    except Exception as exc:  # noqa: BLE001 - Pillow raises many kinds for a cut-off or broken file
        raise unreadable from exc

    if too_small(image.size):
        raise QualityRejected(
            f"{label} is only {image.width}x{image.height}px, too small for its figures to be read.",
            "Send the original screenshot, not a preview of it.",
        )
    if is_blank(image):
        raise QualityRejected(f"{label} is blank: nothing is on it.", "Take the screenshot again.")

    warnings = []
    if image.width < SMALL_WIDTH or (image.width < SMALL_WIDE[0] and image.height < SMALL_WIDE[1]):
        warnings.append(
            f"{label} is only {image.width}x{image.height}px, so small digits may be misread. If something is wrong "
            "below, send the original screenshot: a chat app shrinks the pictures it sends."
        )
    if flat_fraction(image) < PHOTO_FLAT_FRACTION:
        warnings.append(
            f"{label} looks like it may be a photo of a screen. It was accepted, but if numbers "
            f"come out wrong: {SCREENSHOT_FIX.lower()}"
        )

    # A picture stored on its side is saved upright, so the readers and the check page see it that way.
    if source_format in ("PNG", "JPEG") and not turned:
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
