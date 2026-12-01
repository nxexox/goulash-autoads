import pytest

from autotarget.accounts.models import User
from autotarget.businesses.models import Business
from autotarget.campaigns.models import AdDraft
from autotarget.pipeline import plan
from autotarget.semantics.models import Cluster, NegativeKeyword

pytestmark = pytest.mark.django_db
SETTINGS = {
    "regions": [{"id": 54, "name": "Екатеринбург"}],
    "placements": {"network": False, "maps": True},
    "schedule": {"mode": "hours", "from": 9, "to": 21},
    "goal": None,
    "budget": "30000",
    "start": "2026-11-20",
    "end": "2026-12-19",
    "sitelinks": [{"title": "Цены", "description": "", "url": "u"}],
    "callouts": ["Онлайн-запись"],
    "photos": [{"url": "p", "width": 1000, "height": 1000}],
}


@pytest.fixture
def business():
    b = Business.objects.create(
        user=User.objects.create(username="o"), site_url="https://nebo.salon/", name="НЕБО", ad_settings=SETTINGS
    )
    nails = Cluster.objects.create(
        business=b,
        name="маникюр",
        is_selected=True,
        priority=2,
        keywords=["маникюр цена"],
        landing_url="https://nebo.salon/manikyur",
    )
    AdDraft.objects.create(cluster=nails, titles=["Маникюр от 900 ₽"], texts=["Запишитесь онлайн"])
    Cluster.objects.create(business=b, name="брови", is_selected=False, keywords=["брови"])
    NegativeKeyword.objects.create(business=b, phrase="плитки", source="llm")
    return b


def test_build_takes_selected_groups_with_ads(business):
    p = plan.build(business)
    assert p["campaign"]["strategy"] == plan.STRATEGY_CLICKS and p["campaign"]["regions"] == [54]
    assert p["campaign"]["negative_keywords"] == ["плитки"]
    assert [g["name"] for g in p["groups"]] == ["маникюр"]
    assert p["groups"][0]["landing_url"] == "https://nebo.salon/manikyur"
    assert p["photos"] == []  # no network placement — no photos


def test_goal_switches_strategy_to_conversions(business):
    business.ad_settings = {**SETTINGS, "goal": {"counter_id": 1, "goal_id": 11, "name": "Отправка формы"}}
    p = plan.build(business)
    assert p["campaign"]["strategy"] == plan.STRATEGY_CONVERSIONS and p["campaign"]["counter_ids"] == [1]


def test_summary_is_plain_language(business):
    lines = plan.summary(plan.build(business))
    assert lines[0] == "Покажем рекламу в поиске Яндекса, на Яндекс Картах, с 9:00 до 21:00."
    assert "не больше 30 000 ₽" in lines[1]
    assert "1 услугу: маникюр" in lines[3] and "по 1 слову" in lines[4]


@pytest.mark.parametrize(
    "n,expected",
    [(1, "1 услугу"), (2, "2 услуги"), (5, "5 услуг"), (11, "11 услуг"), (21, "21 услугу"), (104, "104 услуги")],
)
def test_plural(n, expected):
    assert plan.plural(n, "услугу", "услуги", "услуг") == expected


def test_the_main_directory_point_goes_with_the_ads(business):
    from autotarget.businesses.models import Profile
    from autotarget.engine import payloads

    points = [
        {"id": 2, "name": "Небо", "address": "Ереванская улица, 24", "checked": False, "main": False},
        {"id": 1, "name": "Небо", "address": "улица Кузнецова, 2Б", "checked": True, "main": True},
    ]
    Profile.objects.create(business=business, version=1, data={"organizations": points})
    p = plan.build(business)
    assert p["organization"] == {"id": 1, "name": "Небо", "address": "улица Кузнецова, 2Б"}
    assert plan.summary(p)[-1] == "Под объявлениями покажем вашу карточку из Яндекс Карт: Небо, улица Кузнецова, 2Б."
    ad = payloads.ad(p["groups"][0], 10, None, [], [], p["organization"]["id"])
    assert ad["ResponsiveAd"]["BusinessId"] == 1
    assert "BusinessId" not in payloads.ad(p["groups"][0], 10, None, [], [])["ResponsiveAd"]


def test_metrika_not_firing_on_the_ad_pages_means_a_clicks_strategy(business):
    business.ad_settings = {
        **SETTINGS,
        "goal": {"counter_id": 1, "goal_id": 11, "name": "Отправка формы"},
        "site_check": {"tracking_broken": True},
    }
    assert plan.build(business)["campaign"]["strategy"] == plan.STRATEGY_CLICKS
