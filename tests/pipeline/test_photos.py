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


def test_library_binds_a_service_page_photo_and_groups_get_their_own_first():
    import io

    from PIL import Image

    def fetch(url):
        out = io.BytesIO()
        Image.new("RGB", (1200, 900)).save(out, "JPEG")
        return out.getvalue()

    pages = {"https://x.ru/a.jpg": "https://x.ru/manikyur/", "https://x.ru/b.jpg": "https://x.ru/"}
    lib = photos.library(list(pages), pages, fetch, {"маникюр": "https://x.ru/manikyur", "педикюр": "https://x.ru/p"})
    assert {p["url"]: p["groups"] for p in lib} == {"https://x.ru/a.jpg": ["маникюр"], "https://x.ru/b.jpg": []}
    assert [p["url"] for p in photos.for_group(lib, "маникюр")] == ["https://x.ru/a.jpg", "https://x.ru/b.jpg"]
    assert [p["url"] for p in photos.for_group(lib, "педикюр")] == ["https://x.ru/b.jpg"]
    lib[1]["enabled"] = False
    assert photos.for_group(lib, "педикюр") == []


def test_an_upload_is_checked_and_stored(settings, tmp_path):
    import io

    from PIL import Image

    settings.MEDIA_ROOT = tmp_path
    small, big = io.BytesIO(), io.BytesIO()
    Image.new("RGB", (300, 300)).save(small, "PNG")
    Image.new("RGB", (1000, 800)).save(big, "PNG")
    assert photos.save_upload(1, small.getvalue())[1].startswith("слишком маленькое")
    assert photos.save_upload(1, b"not an image")[1].startswith("это не фото")
    photo, problem = photos.save_upload(1, big.getvalue())
    assert not problem and photo["source"] == "upload" and photo["url"].startswith("/media/photos/1/")
    assert photos.read(photo["url"], lambda u: None)[:2] == b"\xff\xd8"  # JPEG from disk, not over HTTP
