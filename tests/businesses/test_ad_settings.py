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
    assert s["goal"] == {"counter_id": 1, "goal_id": 11, "name": "Отправка формы", "action": "booking"}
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


def test_group_choice_keeps_only_what_the_owner_changed():
    from autotarget.businesses.ad_settings import _group_choice

    groups = {1: "A", 2: "B", 3: "C", 4: "D"}
    post = {
        "group-1": "",  # was in the ads, unticked -> removed by the owner
        "was-1": "1",
        "group-2": "on",  # left out by the service, ticked -> added by the owner
        "was-2": "",
        "was-3": "",  # left out by the service, untouched -> the service's call, may come back with budget
        "group-4": "on",  # added earlier, still ticked -> stays added
        "was-4": "1",
        "ov-4": "in",
    }
    assert _group_choice(post, groups) == (["A"], ["B", "D"])
    assert _group_choice({"group-1": "on"}, {1: "A", 2: "B"}) == (["B"], [])  # an older form: unticked = removed


def test_goals_are_offered_requests_first_with_what_they_mean():
    metrika = [{"id": 1, "site": "nebo.salon", "goals": [
        {"id": 10, "name": "Автоцель: поиск по сайту", "type": "search"},
        {"id": 11, "name": "Автоцель: отправка формы", "type": "form"},
    ]}]  # fmt: skip
    groups = ad_settings.goal_groups(metrika, "https://nebo.salon")
    assert [title for title, _ in groups] == ["Подходят как заявка", "Другие действия"]
    assert groups[0][1][0][0] == "1:11" and "форму" in groups[0][1][0][2]


def test_auto_goal_is_never_a_half_action():
    goals = [{"id": 1, "name": "Автоцель: заполнил контактные данные", "type": "contact_data"},
             {"id": 2, "name": "Автоцель: поиск по сайту", "type": "search"},
             {"id": 3, "name": "Автоцель: клик по email", "type": "email"}]  # fmt: skip
    metrika = [{"id": 9, "site": "nebo.salon", "goals": goals}]
    assert ad_settings.pick_goal(metrika, "https://nebo.salon", ["form"])["goal_id"] == 3
    assert ad_settings.pick_goal([{**metrika[0], "goals": goals[:2]}], "https://nebo.salon", ["form"]) is None


def test_goal_reason_names_the_action_the_goal_was_found_for():
    metrika = [
        {
            "id": 1,
            "site": "shop.ru",
            "goals": [{"id": 5, "name": "Отправил контактные данные", "type": "contact_data_sent"}],
        }
    ]
    profile = {"suggested_goals": ["purchase", "form"]}
    s = ad_settings.defaults(profile, REGIONS, metrika, "https://shop.ru/", Decimal("28000"), TODAY)
    text = ad_settings.why(s, profile)["goal"]["auto"]
    assert "покупают на сайте, но такой цели в вашей Метрике нет" in text and "оставляют заявку" in text


def test_purchase_prefers_a_finished_order_and_goal_follows_new_metrika_goals():
    goals = [{"id": 5, "name": "Автоцель: отправил контактные данные", "type": "contact_data_sent"}]
    metrika = [{"id": 1, "site": "shop.ru", "goals": goals}]
    profile = {"suggested_goals": ["purchase", "form"]}
    s = ad_settings.defaults(profile, REGIONS, metrika, "https://shop.ru/", Decimal("28000"), TODAY)
    assert s["goal"]["goal_id"] == 5
    goals += [
        {"id": 6, "name": "Автоцель: начало оформления заказа", "type": "action"},
        {"id": 7, "name": "Автоцель: возврат из платежной системы", "type": "payment_system"},
        {"id": 8, "name": "Автоцель: успешный заказ", "type": "action"},
    ]
    assert ad_settings.refresh_goal(s, profile, metrika, "https://shop.ru/") and s["goal"]["goal_id"] == 8
    s["goal"] = {"counter_id": 1, "goal_id": 7, "name": "x"}  # the owner chose — leave it
    assert not ad_settings.refresh_goal(s, profile, metrika, "https://shop.ru/")


def test_no_maps_for_an_online_service_or_an_address_abroad():
    profile = {"address": {"text": "Dover, DE, США"}, "service_area": {"text": "Международная платформа"}}
    s = ad_settings.defaults(profile, [ad_settings.RUSSIA], [], "https://p.com/", Decimal("28000"), TODAY)
    assert s["placements"]["maps"] is False
    assert "работаете онлайн" in ad_settings.why(s, profile)["maps"]["auto"]
    assert not ad_settings.maps_fit({"address": {"text": "Dover"}}, [ad_settings.RUSSIA])


def test_several_regions_and_service_priorities_from_the_form():
    current = {**settings(), "region_options": REGIONS + [{"id": 2, "name": "Санкт-Петербург"}]}
    post = form(budget="28000", end="2026-12-19", start="2026-11-20")
    post.setlist("region", ["54", "2", "54"])
    post.update({"prio-1": "high", "prio-2": "", "prio-3": "low"})
    new, errors = ad_settings.parse(post, current, METRIKA, {1: "Маникюр", 2: "Педикюр", 3: "Брови"}, TODAY)
    assert not errors
    assert [r["id"] for r in new["regions"]] == [54, 2] and ad_settings.region_key(new["regions"]) == "2,54"
    assert new["priorities"] == {"Маникюр": "high", "Брови": "low"}
    assert ad_settings.owner_regions(new) == new["regions"]  # suggested was Екатеринбург alone
    assert ad_settings.local_profile({"city": {"text": "Екатеринбург"}}, new)["city"]["text"] == (
        "Екатеринбург, Санкт-Петербург"
    )
    post.setlist("region", [])
    _, errors = ad_settings.parse(post, current, METRIKA, {}, TODAY)
    assert any("хотя бы один" in e for e in errors)


def test_a_goal_that_counts_visits_is_not_suggested():
    goals = [
        {"id": 1, "name": "Посещение сайта", "type": "url"},
        {"id": 2, "name": "Автоцель: отправка формы", "type": "form"},
    ]
    metrika = [{"id": 9, "site": "shop.ru", "goals": goals}]
    assert ad_settings.pick_goal(metrika, "https://shop.ru/", ["form"], exclude=[2])["goal_id"] == 1
    s = {"goal": {"counter_id": 9, "goal_id": 2, "name": "x"}, "suggested": {"goal": "9:2"}}
    s["site_check"] = {"false_goals": [2]}
    assert ad_settings.refresh_goal(s, {"suggested_goals": ["form"]}, metrika, "https://shop.ru/")
    assert s["goal"]["goal_id"] == 1
    s = {"goal": {"counter_id": 9, "goal_id": 2, "name": "x"}, "suggested": {"goal": "9:2"}}
    s["site_check"] = {"false_goals": [1, 2]}  # nothing left: no goal is better than one counting visits
    assert ad_settings.refresh_goal(s, {"suggested_goals": ["form"]}, metrika, "https://shop.ru/")
    assert s["goal"] is None
