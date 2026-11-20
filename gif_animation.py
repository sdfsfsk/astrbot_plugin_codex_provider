"""Validate native GIFs and build looping GIFs from PNG sprite sheets."""

import hashlib
import io
import math

from PIL import Image, ImageSequence

GIF_DEFAULT_FRAMES = 9
GIF_DEFAULT_FPS = 10
GIF_NATIVE_MAX_FRAMES = 16
GIF_MAX_FRAMES = 36
GIF_MAX_FPS = 30
GIF_MAX_NATIVE_PIXELS = 64 * 1024 * 1024
GIF_MAX_SHEET_PIXELS = 16 * 1024 * 1024
GIF_MAX_FRAME_SIZE = 512


def validate_gif_settings(frames: int, fps: int) -> tuple[int, int]:
    """Validate the animation frame count and playback rate.

    Args:
        frames: Number of native GIF frames or storyboard cells.
        fps: Target playback frames per second.

    Returns:
        The validated frame count and playback rate.

    Raises:
        ValueError: If a setting is not an integer or exceeds its safe range.
    """
    if (
        isinstance(frames, bool)
        or not isinstance(frames, int)
        or not 2 <= frames <= GIF_MAX_FRAMES
    ):
        raise ValueError(f"GIF 帧数必须是 2～{GIF_MAX_FRAMES} 的整数。")
    if isinstance(fps, bool) or not isinstance(fps, int) or not 1 <= fps <= GIF_MAX_FPS:
        raise ValueError(f"GIF 帧率必须是 1～{GIF_MAX_FPS} 的整数。")
    return frames, fps


def validate_native_gif(data: bytes) -> None:
    """Decode the frames of an upstream GIF without changing its bytes.

    Args:
        data: The original GIF returned by the image API.

    Raises:
        ValueError: If the file is unreadable, static, or exceeds decode limits.
    """
    if not data.endswith(b";"):
        raise ValueError("响应不是完整的 GIF 文件。")
    frames = total_pixels = 0
    try:
        with Image.open(io.BytesIO(data), formats=("GIF",)) as image:
            for frames, frame in enumerate(ImageSequence.Iterator(image), 1):
                total_pixels += frame.width * frame.height
                if (
                    frames > GIF_NATIVE_MAX_FRAMES
                    or total_pixels > GIF_MAX_NATIVE_PIXELS
                ):
                    raise ValueError("GIF 帧数或总像素超过安全上限。")
                frame.load()
    except (OSError, EOFError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取响应中的 GIF 文件。") from exc
    if frames < 2:
        raise ValueError("上游没有返回多帧动图。")


def sprite_sheet_to_gif(data: bytes, frames: int, fps: int) -> bytes:
    """Slice a row-major PNG sprite sheet and encode a looping GIF.

    Args:
        data: PNG bytes containing an evenly spaced animation grid.
        frames: Number of populated cells, read left to right, top to bottom.
        fps: Target playback rate, rounded to GIF's centisecond precision.

    Returns:
        Animated GIF bytes with a shared palette and unlimited looping.

    Raises:
        ValueError: If the input is invalid, oversized, too small, or static.
    """
    frames, fps = validate_gif_settings(frames, fps)
    columns = math.isqrt(frames - 1) + 1
    rows = (frames + columns - 1) // columns
    try:
        with Image.open(io.BytesIO(data)) as source:
            if source.format != "PNG":
                raise ValueError("GIF 分镜必须是 PNG 图片。")
            if source.width * source.height > GIF_MAX_SHEET_PIXELS:
                raise ValueError("GIF 分镜图片像素超过安全上限。")
            if source.width < columns * 16 or source.height < rows * 16:
                raise ValueError("GIF 分镜图片太小，无法按配置切片。")
            sheet = source.convert("RGBA")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取 GIF 分镜图片。") from exc

    cell_width = sheet.width // columns
    cell_height = sheet.height // rows
    scale = min(1.0, GIF_MAX_FRAME_SIZE / max(cell_width, cell_height))
    size = (max(1, round(cell_width * scale)), max(1, round(cell_height * scale)))
    palette_source = Image.new("RGB", sheet.size, "white")
    palette_source.paste(sheet, mask=sheet.getchannel("A"))
    palette_source.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
    palette = palette_source.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    colors = palette.getpalette()
    colors = colors + [0] * (768 - len(colors))
    encoded_frames = []
    fingerprints = set()
    has_transparency = False
    for index in range(frames):
        row, column = divmod(index, columns)
        frame = sheet.crop(
            (
                column * sheet.width // columns,
                row * sheet.height // rows,
                (column + 1) * sheet.width // columns,
                (row + 1) * sheet.height // rows,
            )
        ).resize(size, Image.Resampling.LANCZOS)
        fingerprints.add(hashlib.sha256(frame.tobytes()).digest())
        alpha = frame.getchannel("A")
        rgb = Image.new("RGB", size, "white")
        rgb.paste(frame, mask=alpha)
        indexed = rgb.quantize(palette=palette, dither=Image.Dither.NONE)
        indexed.putpalette(colors)
        if alpha.getextrema()[0] < 128:
            indexed.paste(
                255, mask=alpha.point(lambda value: 255 if value < 128 else 0)
            )
            has_transparency = True
        encoded_frames.append(indexed)
    if len(fingerprints) < 2:
        raise ValueError("分镜没有可区分的动作变化，已取消生成静态假动图。")

    durations = [
        (round((index + 1) * 100 / fps) - round(index * 100 / fps)) * 10
        for index in range(frames)
    ]
    output = io.BytesIO()
    options = {"transparency": 255, "background": 255} if has_transparency else {}
    encoded_frames[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=encoded_frames[1:],
        duration=durations,
        loop=0,
        disposal=2,
        optimize=False,
        **options,
    )
    return output.getvalue()
