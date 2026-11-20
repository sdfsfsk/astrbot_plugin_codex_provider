"""Storyboard slicing, palette, transparency and playback regression tests."""

import io
import math

import pytest
from PIL import Image

from astrbot_plugin_codex_provider import gif_animation


def _sheet(frames=9, *, width=None, height=None, transparent=False, repeated=False):
    columns = math.isqrt(frames - 1) + 1
    rows = (frames + columns - 1) // columns
    width = width or columns * 32
    height = height or rows * 32
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    for index in range(frames):
        row, column = divmod(index, columns)
        left, top = column * width // columns, row * height // rows
        right, bottom = (column + 1) * width // columns, (row + 1) * height // rows
        color = ((index // 2 if repeated else index) * 6, 50, 100, 255)
        box = (
            (left + 3, top + 3, right - 3, bottom - 3)
            if transparent
            else (left, top, right, bottom)
        )
        image.paste(color, box)
        if transparent:
            image.paste((0, 0, 0, 255), (left + 8, top + 8, left + 12, top + 12))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@pytest.mark.parametrize("frames", [2, 3, 4, 9, 10, 16, 25, 36])
def test_grid_is_sliced_in_row_major_order(frames):
    data = gif_animation.sprite_sheet_to_gif(_sheet(frames), frames, 10)
    with Image.open(io.BytesIO(data)) as result:
        assert result.format == "GIF"
        assert result.n_frames == frames
        assert result.size == (32, 32)
        assert result.info["loop"] == 0
        total = 0
        for index in range(frames):
            result.seek(index)
            assert result.convert("RGB").getpixel((16, 16)) == (index * 6, 50, 100)
            total += result.info["duration"]
        assert total == frames * 100


def test_non_divisible_dimensions_are_normalized():
    data = gif_animation.sprite_sheet_to_gif(_sheet(width=101, height=103), 9, 10)
    with Image.open(io.BytesIO(data)) as result:
        assert result.size == (33, 34)
        assert result.n_frames == 9


def test_shared_palette_keeps_transparency_and_visible_black():
    data = gif_animation.sprite_sheet_to_gif(_sheet(transparent=True), 9, 10)
    with Image.open(io.BytesIO(data)) as result:
        for index in range(result.n_frames):
            result.seek(index)
            rgba = result.convert("RGBA")
            assert rgba.getpixel((0, 0))[3] == 0
            assert rgba.getpixel((9, 9)) == (0, 0, 0, 255)
            assert rgba.getpixel((16, 16))[3] == 255


def test_gif_delays_follow_centisecond_precision():
    data = gif_animation.sprite_sheet_to_gif(_sheet(), 9, 24)
    with Image.open(io.BytesIO(data)) as result:
        delays = []
        for index in range(result.n_frames):
            result.seek(index)
            delays.append(result.info["duration"])
        assert all(delay >= 30 and delay % 10 == 0 for delay in delays)
        assert abs(sum(delays) - 9 * 1000 / 24) <= 5


def test_repeated_frames_keep_the_total_duration():
    data = gif_animation.sprite_sheet_to_gif(_sheet(repeated=True), 9, 10)
    with Image.open(io.BytesIO(data)) as result:
        total = 0
        for index in range(result.n_frames):
            result.seek(index)
            total += result.info["duration"]
        assert total == 900
        assert result.n_frames >= 2


@pytest.mark.parametrize(
    ("frames", "fps"),
    [(1, 10), (37, 10), (9, 0), (9, 31), (True, 10), (9.5, 10), (9, "10")],
)
def test_invalid_animation_settings_are_rejected(frames, fps):
    with pytest.raises(ValueError):
        gif_animation.validate_gif_settings(frames, fps)


def test_identical_cells_are_not_a_fake_animation():
    image = Image.new("RGB", (96, 96), "red")
    output = io.BytesIO()
    image.save(output, format="PNG")
    with pytest.raises(ValueError, match="动作变化"):
        gif_animation.sprite_sheet_to_gif(output.getvalue(), 9, 10)


def test_oversized_sheet_is_rejected_before_decoding(monkeypatch):
    monkeypatch.setattr(gif_animation, "GIF_MAX_SHEET_PIXELS", 100)
    with pytest.raises(ValueError, match="像素"):
        gif_animation.sprite_sheet_to_gif(_sheet(), 9, 10)
