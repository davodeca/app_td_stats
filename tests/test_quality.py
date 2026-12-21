"""Input quality gate: what is accepted, what is rejected, and what the player is told."""
from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image, ImageDraw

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


def chart_picture(size=(1179, 2556)) -> bytes:
    """A price chart with nothing table-like on it: candles on a dark ground."""
    image = Image.new("RGB", size, (19, 23, 34))
    draw = ImageDraw.Draw(image)
    rng = np.random.default_rng(3)
    level = size[1] // 2
    for x in range(20, size[0] - 160, 26):
        step = int(rng.integers(-60, 61))
        draw.line([(x + 8, level - 70), (x + 8, level + 70)], fill=(120, 123, 134), width=2)
        draw.rectangle([x, min(level, level + step), x + 16, max(level, level + step) + 2],
                       fill=(8, 153, 129) if step < 0 else (242, 54, 69))
        level = min(max(level + step, 300), size[1] - 300)
    return quality.to_png(image)


def test_a_chart_is_accepted_though_it_has_no_table():
    """The gate used to refuse every picture without a table on it, and with it the whole upload."""
    data = chart_picture()
    assert not quality.looks_tabular(Image.open(io.BytesIO(data)))
    checked = quality.check_image(data, "File 1")
    assert checked.warnings == [] and checked.data == data


def test_a_crop_of_one_order_card_is_accepted():
    whole = Image.open(io.BytesIO(chart_picture()))
    assert quality.check_image(quality.to_png(whole.crop((0, 1000, 1179, 1420)))).warnings == []


def test_a_shrunken_screenshot_is_accepted_with_a_warning(fixtures):
    checked = quality.check_image((fixtures / "too_small.png").read_bytes(), "File 2")
    assert len(checked.warnings) == 1 and "800x450px" in checked.warnings[0]
    phone = Image.open(io.BytesIO(chart_picture())).resize((590, 1280))  # what a chat app makes of it
    assert "original screenshot" in quality.check_image(quality.to_png(phone)).warnings[0]


def test_a_thumbnail_is_rejected_with_the_fix():
    small = Image.open(io.BytesIO(chart_picture())).resize((160, 347))
    with pytest.raises(quality.QualityRejected) as caught:
        quality.check_image(quality.to_png(small), "File 3")
    assert "160x347px" in caught.value.reason and "original screenshot" in caught.value.fix


def test_a_broken_or_enormous_file_is_rejected_and_never_an_error():
    data = chart_picture()
    for broken in (data[: len(data) // 2], data[:40], b"GIF89a", b"\xff\xd8\xff\xe0" + b"0" * 50):
        with pytest.raises(quality.QualityRejected):
            quality.check_image(broken, "File 1")
    huge = io.BytesIO()
    Image.new("1", (20000, 20000)).save(huge, "PNG")
    with pytest.raises(quality.QualityRejected) as caught:
        quality.check_image(huge.getvalue(), "File 2")
    assert "far larger than a screenshot" in caught.value.reason


@pytest.mark.parametrize("kind", ["WEBP", "GIF", "BMP", "TIFF"])
def test_other_picture_types_are_converted(kind):
    buffer = io.BytesIO()
    Image.open(io.BytesIO(chart_picture())).save(buffer, kind)
    checked = quality.check_image(buffer.getvalue())
    assert checked.mime_type == "image/png" and checked.data.startswith(PNG_SIGNATURE)


def test_a_picture_stored_on_its_side_is_saved_upright():
    exif = Image.Exif()
    exif[0x0112] = 6
    buffer = io.BytesIO()
    Image.open(io.BytesIO(chart_picture((1600, 900)))).save(buffer, "JPEG", exif=exif)
    checked = quality.check_image(buffer.getvalue())
    assert checked.image.size == (900, 1600) == Image.open(io.BytesIO(checked.data)).size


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
