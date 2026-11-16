"""Input quality gate: what is accepted, what is rejected, and what the player is told."""
from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from app import quality

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def test_history_screenshot_is_accepted_untouched(fixtures):
    data = (fixtures / "history_1.png").read_bytes()
    checked = quality.check_image(data, "File 1")
    assert checked.warnings == []
    assert checked.mime_type == "image/png"
    assert checked.data == data  # the stored bytes are the uploaded bytes
    assert quality.flat_fraction(checked.image) > 0.9


def test_account_summary_counts_as_tabular(fixtures):
    checked = quality.check_image((fixtures / "account_summary.png").read_bytes())
    assert checked.warnings == []


def test_small_image_is_rejected_with_the_fix(fixtures):
    with pytest.raises(quality.QualityRejected) as caught:
        quality.check_image((fixtures / "too_small.png").read_bytes(), "File 2")
    assert "800x450px" in caught.value.reason and "700px" in caught.value.reason
    assert "full-size screenshot" in caught.value.fix


def test_image_without_a_table_is_rejected(fixtures):
    with pytest.raises(quality.QualityRejected) as caught:
        quality.check_image((fixtures / "not_a_table.png").read_bytes(), "File 3")
    assert "does not show a table" in caught.value.reason
    assert "History tab" in caught.value.fix


def test_blank_image_is_rejected():
    blank = Image.new("RGB", (1200, 900), (19, 23, 34))
    with pytest.raises(quality.QualityRejected):
        quality.check_image(quality.to_png(blank))


def test_camera_photo_of_a_screen_is_rejected(fixtures):
    photo = Image.open(fixtures / "history_1.png")
    exif = Image.Exif()
    exif[0x829A] = 0.0166  # ExposureTime: only a camera writes this
    exif[0x920A] = 4.2  # FocalLength
    buffer = io.BytesIO()
    photo.save(buffer, format="JPEG", quality=92, exif=exif)
    with pytest.raises(quality.QualityRejected) as caught:
        quality.check_image(buffer.getvalue(), "File 4")
    assert "photo of a screen" in caught.value.reason
    assert caught.value.fix == "Use your phone's screenshot, not a photo of the screen."


def test_possible_photo_is_warned_about_but_allowed(fixtures):
    clean = np.asarray(Image.open(fixtures / "history_1.png").convert("RGB"), dtype=np.int16)
    noise = np.random.default_rng(7).integers(-9, 10, size=clean.shape)
    noisy = Image.fromarray(np.clip(clean + noise, 0, 255).astype(np.uint8))
    checked = quality.check_image(quality.to_png(noisy), "File 5")
    assert len(checked.warnings) == 1
    assert "may be a photo of a screen" in checked.warnings[0]


def test_heic_is_converted_to_png_server_side(fixtures):
    source = Image.open(fixtures / "history_1.png").convert("RGB")
    buffer = io.BytesIO()
    try:
        source.save(buffer, format="HEIF", quality=95)
    except Exception as exc:  # no HEIF encoder in this build of pillow-heif
        pytest.skip(f"cannot write a HEIC test file: {exc}")
    checked = quality.check_image(buffer.getvalue(), "File 6")
    assert checked.mime_type == "image/png"
    assert checked.data.startswith(PNG_SIGNATURE)
    assert checked.image.size == source.size


def test_non_image_bytes_are_rejected():
    with pytest.raises(quality.QualityRejected) as caught:
        quality.check_image(b"this is not an image", "File 7")
    assert "could not be opened" in caught.value.reason


def test_second_pass_reads_a_resampled_copy(fixtures):
    image = Image.open(fixtures / "history_1.png").convert("RGB")
    resampled = Image.open(io.BytesIO(quality.second_pass_png(image)))
    assert resampled.size == (2400, 1350)  # 1.5x: a different pixel grid for the second reader
    huge = Image.new("RGB", (3600, 2000))
    capped = Image.open(io.BytesIO(quality.second_pass_png(huge)))
    assert max(capped.size) <= 4000
