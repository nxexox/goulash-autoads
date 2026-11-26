from autotarget.pipeline import fact_check
from autotarget.pipeline.schemas import BusinessProfile

from .test_research import PROFILE

SOURCES = "### https://nebo.salon/\nСалон НЕБО в Екатеринбурге\nНаш адрес: ул. Малышева, д. 51, офис 2\nМаникюр 1 500 ₽"


def profile(**fields) -> BusinessProfile:
    return BusinessProfile.model_validate({**PROFILE, **fields})


def test_an_address_from_the_sources_stays_an_invented_one_is_removed():
    kept, notes = fact_check.check(profile(address={"text": "ул. Малышева, 51", "source": None}), SOURCES)
    assert kept.address.text == "ул. Малышева, 51" and notes == []

    gone, notes = fact_check.check(profile(address={"text": "ул. Станционная, 10", "source": None}), SOURCES)
    assert gone.address is None and "Станционная" in notes[0]

    mixed, _ = fact_check.check(profile(address={"text": "ул. Малышева, 51; ул. Ленина, 5", "source": None}), SOURCES)
    assert mixed.address.text == "ул. Малышева, 51"


def test_a_placeholder_is_not_an_address():
    checked, _ = fact_check.check(profile(address={"text": "Не указан", "source": None}), SOURCES)
    assert checked.address is None


def test_a_city_not_in_the_sources_is_marked_for_the_owner():
    found, _ = fact_check.check(profile(city={"text": "Екатеринбург", "source": "https://nebo.salon/"}), SOURCES)
    assert found.city.source == "https://nebo.salon/"  # «в Екатеринбурге» counts

    guessed, notes = fact_check.check(profile(city={"text": "Новосибирск", "source": "https://nebo.salon/"}), SOURCES)
    assert guessed.city.text == "Новосибирск" and guessed.city.source is None and notes
