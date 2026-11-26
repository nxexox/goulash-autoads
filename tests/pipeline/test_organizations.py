from autotarget.core.http import ApiError
from autotarget.integrations.direct.client import DirectResponse
from autotarget.pipeline import organizations


def card(id_, address, **extra):
    return {
        "Id": id_,
        "Name": "Небо",
        "Address": address,
        "Phone": "+7 (343) 343-06-30",
        "Rubric": "Ногтевая студия",
        "ProfileUrl": f"https://yandex.ru/maps/org/{id_}",
        "IsPublished": "YES",
        **extra,
    }


EKB = (
    "Уральский федеральный округ, Свердловская область, муниципальное образование Екатеринбург, Екатеринбург, "
    "улица Кузнецова, 2Б"
)
MSK = "Центральный федеральный округ, Москва, Ереванская улица, 24"


def test_the_site_city_is_checked_another_city_is_not_and_duplicates_merge():
    points = organizations.choose(
        [card(2, MSK), card(1, EKB), card(3, EKB), card(4, "Москва, Тверская улица, 1", IsPublished="NO")],
        start_text="Салон НЕБО в Екатеринбурге",
        site_text="Салон НЕБО в Екатеринбурге, ул. Кузнецова, 2Б",
    )
    assert [(p["id"], p["city"], p["address"], p["checked"], p["main"]) for p in points] == [
        (1, "Екатеринбург", "улица Кузнецова, 2Б", True, True),
        (2, "Москва", "Ереванская улица, 24", False, False),
    ]


def test_branches_in_one_city_are_all_checked_the_one_on_the_site_is_main():
    points = organizations.choose(
        [card(1, "Москва, Иловайская улица, 3А"), card(2, "Москва, Сходненский тупик, 16")],
        start_text="Грузоперевозки по Москве",
        site_text="Склад: Сходненский тупик, 16",
    )
    assert [(p["id"], p["checked"], p["main"]) for p in points] == [(2, True, True), (1, True, False)]


def test_no_city_named_keeps_every_point_and_a_city_only_card_has_no_street():
    points = organizations.choose([card(1, "Центральный федеральный округ, Москва")], "Вызов сантехника", "")
    assert points[0]["checked"] and points[0]["main"] and (points[0]["city"], points[0]["address"]) == ("Москва", "")


def test_lookup_errors_mean_no_cards_and_only_checked_points_reach_the_model():
    class Down:
        def call(self, *args, **kwargs):
            raise ApiError("direct", "no rights")

    class Up:
        def call(self, service, method, params):
            assert params["SelectionCriteria"] == {"Url": "nebo.salon"}
            return DirectResponse({"Businesses": [card(1, EKB)]}, None, "id")

    assert organizations.find(Down(), "https://nebo.salon/") == []
    assert organizations.find(Up(), "https://www.nebo.salon/")[0]["Id"] == 1
    points = organizations.choose([card(1, EKB), card(2, MSK)], "Екатеринбург", "")
    block = organizations.sources_block(points)
    assert block.startswith("### yandex-business") and "Кузнецова" in block and "Ереванская" not in block
