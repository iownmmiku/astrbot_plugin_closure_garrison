"""卫戍图片渲染使用的排版和校验函数。"""

from PIL import Image, ImageDraw, ImageFont


def wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> tuple[str, ...]:
    lines: list[str] = []
    current = ""
    for character in text:
        candidate = current + character
        if current and text_width(draw, candidate, font) > max_width:
            lines.append(current.rstrip())
            current = character.lstrip()
        else:
            current = candidate
    if current:
        lines.append(current.rstrip())
    return tuple(lines or ("",))


def text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    bounds = draw.textbbox((0, 0), text, font=font)
    return bounds[2] - bounds[0]


def validate_dimensions(image: Image.Image, *, max_pixels: int = 40_000_000) -> None:
    width, height = image.size
    if width <= 0 or height <= 0 or width * height > max_pixels:
        raise ValueError("image dimensions are invalid")
