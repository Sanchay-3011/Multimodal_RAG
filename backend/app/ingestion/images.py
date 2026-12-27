"""Prepare images for storage, and read the text in them. Runs in the parser's child process."""

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image, ImageOps, UnidentifiedImageError

from app.ingestion.detect import ValidationFailed

if TYPE_CHECKING:
    from rapidocr import RapidOCR

logger = logging.getLogger(__name__)

IMAGE_TYPES = frozenset({"png", "jpeg", "webp", "gif"})
MAX_PIXELS = 100_000_000
MAX_SIDE = 1536  # enough to read slides, and keeps requests small
MIN_FIGURE_SIDE = 120  # smaller ones are mostly logos and icons
MAX_OCR_CHARS = 4000

_ocr: "RapidOCR | None" = None


def open_image(path: Path) -> Image.Image:
    """Open an uploaded image, upright and in RGB. An animation gives its first frame."""
    try:
        with Image.open(path) as source:
            if source.width * source.height > MAX_PIXELS:
                raise ValidationFailed(
                    "image_too_large",
                    f"The image has more than {MAX_PIXELS // 1_000_000} million pixels.",
                )
            source.load()
            return _flatten(ImageOps.exif_transpose(source))
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise ValidationFailed("corrupt_file", "The image is damaged or incomplete.") from exc


def _flatten(image: Image.Image) -> Image.Image:
    """Put transparent images on white, or black text on nothing would turn black on black."""
    if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        white = Image.new("RGBA", rgba.size, "white")
        return Image.alpha_composite(white, rgba).convert("RGB")
    return image.convert("RGB")


def save_image(image: Image.Image, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    small = _flatten(image)
    small.thumbnail((MAX_SIDE, MAX_SIDE))
    small.save(target, "JPEG", quality=88)


def read_text(path: Path) -> str:
    """Read the text in a stored image. Returns nothing if there is none."""
    global _ocr
    if _ocr is None:
        from rapidocr import RapidOCR

        _ocr = RapidOCR()
    found = _ocr(path)
    lines = getattr(found, "txts", None) or ()
    return "\n".join(lines)[:MAX_OCR_CHARS]
