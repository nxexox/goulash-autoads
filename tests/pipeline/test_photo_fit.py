from autotarget.pipeline import photo_fit, photos
from simulator import vision

SCORES = {  # (photo, service) -> CLIP cosine
    ("nails", "Маникюр"): 0.31,
    ("nails", "Брови"): 0.2,
    ("logo", "Маникюр"): 0.17,
    ("logo", "Брови"): 0.16,
    ("brows", "Маникюр"): 0.21,
    ("brows", "Брови"): 0.24,
}


def test_photos_bound_to_the_services_they_fit_and_strangers_switched_off(monkeypatch):
    monkeypatch.setattr(vision, "ENABLED", True)
    monkeypatch.setattr(vision, "fit", lambda data, text: SCORES[(data.decode(), text)])
    library = [
        {"url": "https://s/nails", "source": "site", "enabled": True, "groups": []},
        {"url": "https://s/logo", "source": "site", "enabled": True, "groups": []},
        {"url": "https://s/brows", "source": "site", "enabled": True, "groups": []},
        {"url": "https://s/logo", "source": "upload", "enabled": True, "groups": []},  # the owner's: kept on
        {"url": "https://s/logo", "source": "site", "enabled": True, "groups": [], "owner": True},
    ]
    out = photo_fit.fit(library, {"Маникюр": "Маникюр", "Брови": "Брови"}, lambda url: url.rsplit("/", 1)[1].encode())
    assert out[0]["groups"] == ["Маникюр"] and out[0]["enabled"]
    assert not out[1]["enabled"] and out[1]["off_reason"]
    assert out[2]["groups"] == ["Брови"]  # the best the service has, though below BIND
    assert out[3]["enabled"] and out[4]["enabled"] and out[4]["fit"]["Маникюр"] == 0.17
    assert [p["url"] for p in photos.for_group(out, "Брови")] == ["https://s/brows", "https://s/logo", "https://s/logo"]


def test_nothing_changes_without_the_model():
    library = [{"url": "https://s/a", "source": "site", "enabled": True, "groups": []}]
    assert photo_fit.fit(library, {"Маникюр": "Маникюр"}, lambda url: b"x") == library


def test_a_service_nothing_fits_gets_a_drawn_picture():
    from autotarget.pipeline import images

    library = [{"url": "a", "source": "site", "enabled": True, "groups": ["Маникюр"], "fit": {"Маникюр": 0.3}}]
    assert images.missing([], ["Маникюр", "Брови"], library) == ["Брови"]
