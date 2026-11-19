"""Photos for ads on sites and apps: the business's own photos from its site, checked against Direct formats.

Direct REGULAR images: sides 450–5000 px, ratio between 3:4 and 4:3; WIDE: 16:9, at least 1080×607. We pick
large photos and crop them to 1:1 and 16:9 when uploading, so here we only need each photo's size.
"""

import io
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image, UnidentifiedImageError

MIN_SIDE = 600  # smaller photos look blurry once Direct scales them up
MAX_PHOTOS = 5
MAX_BYTES = 8_000_000
SQUARE, WIDE = (1080, 1080), (1920, 1080)


@dataclass(frozen=True)
class Photo:
    url: str
    width: int
    height: int

    @property
    def can_be_wide(self) -> bool:
        return self.width >= WIDE[0] * 0.56 and self.width / self.height >= 1.2


def pick(urls: list[str], fetch: Callable[[str], bytes | None], *, limit: int = MAX_PHOTOS) -> list[Photo]:
    """Largest real photos first; logos, icons and tiny images are skipped by size."""
    photos = []
    for url in urls[:40]:
        size = _size(fetch(url))
        if size and min(size) >= MIN_SIDE:
            photos.append(Photo(url, *size))
    return sorted(photos, key=lambda p: -(p.width * p.height))[:limit]


def crop(data: bytes, target: tuple[int, int]) -> bytes:
    """Centre crop to the target ratio, resize, JPEG. Used by the executor right before AdImages.add."""
    image = Image.open(io.BytesIO(data)).convert("RGB")
    ratio = target[0] / target[1]
    width, height = image.size
    if width / height > ratio:
        new_width = int(height * ratio)
        box = ((width - new_width) // 2, 0, (width + new_width) // 2, height)
    else:
        new_height = int(width / ratio)
        box = (0, (height - new_height) // 2, width, (height + new_height) // 2)
    out = io.BytesIO()
    image.crop(box).resize(target, Image.LANCZOS).save(out, "JPEG", quality=88)
    return out.getvalue()


def _size(data: bytes | None) -> tuple[int, int] | None:
    if not data or len(data) > MAX_BYTES:
        return None
    try:
        return Image.open(io.BytesIO(data)).size
    except (UnidentifiedImageError, OSError):
        return None
