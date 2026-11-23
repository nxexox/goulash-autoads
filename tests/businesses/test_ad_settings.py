from datetime import date
from decimal import Decimal

from django.http import QueryDict

from autotarget.businesses import ad_settings

METRIKA = [
    {
        "id": 1,
        "site": "nebo.salon",
        "goals": [
            {"id": 10, "name": "Поиск по сайту", "type": "search"},
            {"id": 11, "name": "Отправка формы", "type": "form"},
        ],
    },
    {"id": 2, "site": "other.ru", "goals": [{"id": 20, "name": "Звонок", "type": "phone"}]},
]
REGIONS = [{"id": 54, "name": "Екатеринбург"}, {"id": 225, "name": "Вся Россия"}]
TODAY = date(2026, 11, 19)


def settings():
    return ad_settings.defaults(
        {"photos": ["a", "b", "c"], "address": {"text": "ул. Кузнецова"}, "suggested_goals": ["booking", "call"]},
        REGIONS,
        METRIKA,
        "https://www.nebo.salon/",
        Decimal("28000"),
        TODAY,
    )


def test_defaults_follow_profile_and_pick_the_site_goal():
    s = settings()
    assert s["regions"] == [REGIONS[0]] and s["placements"] == {"network": True, "maps": True}
    assert s["goal"] == {"counter_id": 1, "goal_id": 11, "name": "Отправка формы"}  # booking → form goal
    assert (s["start"], s["end"], s["budget"]) == ("2026-11-20", "2026-12-19", "28000")
    assert ad_settings.days(s) == 30


def test_only_goals_of_this_site_are_offered():
    assert ad_settings.goal_choices(METRIKA, "https://nebo.salon/") == [
        ("1:10", "Поиск по сайту"),
        ("1:11", "Отправка формы"),
    ]
    assert ad_settings.pick_goal(METRIKA, "https://unknown.ru/", ["call"]) is None


def form(**fields) -> QueryDict:
    q = QueryDict(mutable=True)
    q.update(fields)
    return q


def test_parse_valid_form():
    new, errors = ad_settings.parse(
        form(
            region="225",
            network="on",
            schedule="hours",
            hour_from="10",
            hour_to="20",
            goal="1:10",
            budget="15 000",
            end="2026-12-04",
            **{"group-7": "on"},
        ),
        settings(),
        METRIKA,
        {7: "Маникюр", 8: "Педикюр"},
        TODAY,
    )
    assert errors == []
    assert new["regions"] == [REGIONS[1]] and new["placements"] == {"network": True, "maps": False}
    assert new["schedule"] == {"mode": "hours", "from": 10, "to": 20}
    assert new["goal"]["goal_id"] == 10 and new["budget"] == "15000" and new["excluded_groups"] == ["Педикюр"]


def test_parse_rejects_budget_below_direct_minimum_and_too_long_period():
    _, errors = ad_settings.parse(form(budget="1000", end="2026-12-19"), settings(), METRIKA, {}, TODAY)
    assert "1500 ₽" in errors[0]  # 30 days × 50 ₽
    _, errors = ad_settings.parse(form(budget="100000", end="2027-06-01"), settings(), METRIKA, {}, TODAY)
    assert "90 дней" in errors[0]


def test_period_must_end_after_it_starts():
    _, errors = ad_settings.parse(form(budget="1000", end="2026-11-20"), settings(), METRIKA, {}, TODAY)
    assert "от 2 до 90 дней" in errors[0]  # start 20.11 = end 20.11 is a zero-length period for Direct


def test_goal_label_hides_metrika_prefix():
    assert ad_settings.goal_label("Автоцель: переход в мессенджер") == "Переход в мессенджер"
    assert ad_settings.goal_label("Отправка формы") == "Отправка формы"


def test_why_says_what_is_set_and_why_and_what_it_was_after_a_change():
    from autotarget.businesses import ad_settings as s

    profile = {"photos": [], "address": None, "city": {"text": "Казань"}, "suggested_goals": []}
    settings = s.remember_suggestion(
        {
            "regions": [{"id": 43, "name": "Казань"}],
            "region_options": [{"id": 43, "name": "Казань"}, {"id": 225, "name": "Вся Россия"}],
            "placements": {"network": False, "maps": False},
            "schedule": {"mode": "always"},
            "goal": None,
        }
    )
    why = s.why(settings, profile)
    assert why["maps"]["default"] == "" and why["maps"]["auto"].startswith("Реклама на Яндекс Картах выключена")
    assert why["maps"]["changed"].startswith("Вы включили рекламу на Картах")
    assert why["region"]["default"] == "43" and "Казань" in why["region"]["auto"]
