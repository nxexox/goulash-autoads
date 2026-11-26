from django.http import QueryDict

from autotarget.businesses.profile_form import OWNER, ProfileEditor

ORIGINAL = {
    "name": "НЕБО",
    "activity": {"text": "Маникюр", "source": "https://nebo.salon/"},
    "city": {"text": "Екатеринбург", "source": None},
    "address": None,
    "service_area": {"text": "В салоне", "source": "https://nebo.salon/"},
    "services": [
        {"name": "Маникюр", "price": "от 900 ₽", "source": "https://nebo.salon/manikyur"},
        {"name": "Курсы", "price": None, "source": "https://nebo.salon/obuchenie"},
    ],
    "advantages": [{"text": "9 лет работы", "source": "https://nebo.salon/"}],
    "audience": [],
    "not_offered": [{"text": "Выезд на дом", "source": None}],
    "contacts": {"phones": ["+73433430630"]},
}


def post(**fields) -> QueryDict:
    data = QueryDict(mutable=True)
    for key, value in fields.items():
        data[key.replace("__", "-")] = value
    return data


def test_from_data_marks_assumptions_and_shows_no_empty_rows():
    editor = ProfileEditor.from_data(ORIGINAL)
    assert editor.facts["city"].is_assumption and not editor.facts["activity"].is_assumption
    assert [r.text for r in editor.lists["services"]] == ["Маникюр", "Курсы"]  # empty inputs appear by «+ Добавить»
    assert editor.counts["services"] == 2 and editor.counts["audience"] == 0
    assert editor.lists["not_offered"][0].is_assumption


def test_owner_edits_become_confirmed_facts():
    editor = ProfileEditor.from_post(
        post(
            name="НЕБО",
            activity="Маникюр",
            city="Екатеринбург",
            address="ул. Кузнецова, 2Б",
            service_area="В салоне",
            services__count="3",
            services__0__text="Маникюр",
            services__0__price="от 900 ₽",
            services__0__keep="on",
            services__1__text="Курсы",
            services__1__keep="",  # unchecked: not advertised
            services__2__text="Педикюр",
            services__2__price="от 1 900 ₽",
            services__2__keep="on",
            not_offered__count="1",
            not_offered__0__text="Выезд на дом",
            not_offered__0__keep="on",
            advantages__count="0",
            audience__count="0",
        ),
        ORIGINAL,
    )
    assert editor.errors == []
    data = editor.to_data(ORIGINAL)
    assert data["services"] == [
        {"name": "Маникюр", "price": "от 900 ₽", "source": "https://nebo.salon/manikyur"},
        {"name": "Педикюр", "price": "от 1 900 ₽", "source": OWNER},
    ]
    assert data["activity"]["source"] == "https://nebo.salon/"  # unchanged text keeps its source
    assert data["city"] == {"text": "Екатеринбург", "source": OWNER}  # assumption confirmed by the owner
    assert data["address"]["source"] == OWNER
    assert data["not_offered"] == [{"text": "Выезд на дом", "source": OWNER}]
    assert data["contacts"] == ORIGINAL["contacts"]


def test_profile_without_services_is_rejected():
    editor = ProfileEditor.from_post(post(name="НЕБО", services__count="1", services__0__text="Маникюр"), ORIGINAL)
    assert editor.errors and "услугу" in editor.errors[0]


def test_rows_added_by_button_and_gaps_after_deleting_them_are_parsed():
    editor = ProfileEditor.from_post(
        post(
            name="НЕБО",
            services__count="5",  # 2 existing + 3 added by «+», the middle one then deleted again
            services__0__text="Маникюр",
            services__0__keep="on",
            services__1__text="Курсы",
            services__1__keep="",  # the bin on an existing row
            services__2__text="Педикюр",
            services__2__keep="on",
            services__4__text="Шугаринг",
            services__4__keep="on",
            advantages__count="1",
            advantages__0__text="",  # added and left empty
            advantages__0__keep="on",
        ),
        ORIGINAL,
    )
    assert editor.errors == []
    assert [r.text for r in editor.lists["services"]] == ["Маникюр", "Педикюр", "Шугаринг"]
    assert editor.to_data(ORIGINAL)["advantages"] == []
    assert editor.counts["services"] == 5  # a re-rendered form keeps counting new rows from here


def test_generation_inputs_are_services_city_exclusions_and_advantages_only():
    from autotarget.businesses.profile_form import affects_generation, describe_changes

    assert not affects_generation(ORIGINAL, {**ORIGINAL, "name": "Новое", "audience": [{"text": "студенты"}]})
    assert not affects_generation(ORIGINAL, {**ORIGINAL, "activity": {"text": "Другое", "source": None}})
    more = {**ORIGINAL, "services": [*ORIGINAL["services"], {"name": "Педикюр", "price": None, "source": "owner"}]}
    assert affects_generation(ORIGINAL, more)
    assert affects_generation(ORIGINAL, {**ORIGINAL, "city": {"text": "Казань", "source": "owner"}})
    assert affects_generation(ORIGINAL, {**ORIGINAL, "not_offered": []})
    assert affects_generation(ORIGINAL, {**ORIGINAL, "advantages": []})
    assert describe_changes(ORIGINAL, more) == ["Добавлено (услуги): «Педикюр»"]


def test_contacts_are_edited_one_per_line_and_booking_links_shown_compact():
    from django.http import QueryDict

    from autotarget.businesses.views import _contacts_from, _contacts_shown

    post = QueryDict(mutable=True)
    post.update(
        {
            "contacts-phones": "+7 900 000-00-00\n\n",
            "contacts-booking": "https://x.yclients.com/company/1",
            "contacts-messengers": "https://t.me/a\nhttps://vk.com/a",
        }
    )
    assert _contacts_from(post) == {
        "phones": ["+7 900 000-00-00"],
        "booking": ["https://x.yclients.com/company/1"],
        "messengers": ["https://t.me/a", "https://vk.com/a"],
    }
    shown = _contacts_shown({"booking": [f"https://x.yclients.com/company/1/s?o={i}" for i in range(9)]})
    assert shown["booking"] == ["https://x.yclients.com/company/1"]
