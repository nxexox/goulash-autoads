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


# --- the photo library: every photo the owner can put in ads, on the preview screen ------------------------------
# One dict per photo in business.ad_settings["photos"]: url, width, height, source («site» | «upload»), page (the site
# page it came from), enabled (an unchecked photo stays in the library, just unused), groups (services it is bound
# to; empty — any service). Older plans hold only url/width/height: missing keys read as enabled and unbound.
LIBRARY_MAX = 12
PER_AD = 5
MIN_UPLOAD_SIDE = 450  # Direct's minimum


def library(
    urls: list[str], pages: dict[str, str], fetch: Callable[[str], bytes | None], landings: dict[str, str]
) -> list[dict]:
    """Site photos for the library, largest first; a photo found on a service's own page is bound to it."""
    picked = pick(urls, fetch, limit=LIBRARY_MAX)
    out = []
    for i, p in enumerate(picked):
        page = pages.get(p.url, "")
        groups = [name for name, landing in landings.items() if page and _same_page(page, landing)]
        out.append(
            {
                "url": p.url,
                "width": p.width,
                "height": p.height,
                "source": "site",
                "page": page,
                "enabled": i < PER_AD or bool(groups),
                "groups": groups,
            }
        )
    return out


def for_group(items: list[dict], name: str, limit: int = PER_AD) -> list[dict]:
    """The group's own photos first, then the unbound ones; disabled photos never."""
    from .photo_fit import best_first

    on = [p for p in items if p.get("enabled", True)]
    own = best_first([p for p in on if name in p.get("groups", [])], name)
    general = best_first([p for p in on if not p.get("groups")], name)
    return (own + general)[:limit]


def enabled(items: list[dict]) -> list[dict]:
    return [p for p in items if p.get("enabled", True)]


def read(url: str, fetch: Callable[[str], bytes | None]) -> bytes | None:
    """An uploaded photo from disk, a site photo by HTTP."""
    from django.conf import settings

    if url.startswith(settings.MEDIA_URL):
        path = (settings.MEDIA_ROOT / url.removeprefix(settings.MEDIA_URL)).resolve()
        return path.read_bytes() if path.is_relative_to(settings.MEDIA_ROOT.resolve()) and path.exists() else None
    return fetch(url)


def save_upload(business_id: int, data: bytes) -> tuple[dict | None, str]:
    """A photo the owner uploads: checked (an image, sides ≥ 450 px) and stored as JPEG; (photo, problem)."""
    import uuid

    from django.conf import settings

    if len(data) > MAX_BYTES:
        return None, "файл больше 8 МБ"
    size = _size(data)
    if not size:
        return None, "это не фото (JPEG, PNG или WebP)"
    if min(size) < MIN_UPLOAD_SIDE:
        return None, f"слишком маленькое: {size[0]}×{size[1]}, нужно от {MIN_UPLOAD_SIDE} px по меньшей стороне"
    folder = settings.MEDIA_ROOT / "photos" / str(business_id)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.jpg"
    out = io.BytesIO()
    Image.open(io.BytesIO(data)).convert("RGB").save(out, "JPEG", quality=90)
    (folder / name).write_bytes(out.getvalue())
    url = f"{settings.MEDIA_URL}photos/{business_id}/{name}"
    return {
        "url": url,
        "width": size[0],
        "height": size[1],
        "source": "upload",
        "page": "",
        "enabled": True,
        "groups": [],
    }, ""


def _same_page(a: str, b: str) -> bool:
    return _page_key(a) == _page_key(b)


def _page_key(url: str) -> str:
    url = url.split("#")[0].split("?")[0].rstrip("/")
    return url.removeprefix("https://").removeprefix("http://").removeprefix("www.")
