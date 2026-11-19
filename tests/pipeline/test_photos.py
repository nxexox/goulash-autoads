import io

from PIL import Image

from autotarget.pipeline import photos


def jpeg(width: int, height: int) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (200, 120, 150)).save(out, "JPEG")
    return out.getvalue()


def test_pick_skips_small_and_broken_and_sorts_by_size():
    files = {"small": jpeg(300, 300), "big": jpeg(2000, 1500), "mid": jpeg(900, 900), "broken": b"<html>"}
    picked = photos.pick(list(files) + ["missing"], files.get)
    assert [p.url for p in picked] == ["big", "mid"]
    assert picked[0].can_be_wide and not picked[1].can_be_wide


def test_crop_produces_direct_formats():
    square = Image.open(io.BytesIO(photos.crop(jpeg(1600, 1200), photos.SQUARE)))
    wide = Image.open(io.BytesIO(photos.crop(jpeg(1600, 1200), photos.WIDE)))
    assert square.size == (1080, 1080) and wide.size == (1920, 1080)
