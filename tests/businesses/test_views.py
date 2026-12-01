from datetime import date, timedelta

import pytest
from django.urls import reverse
from procrastinate.contrib.django.models import ProcrastinateJob

from autotarget.accounts.models import User
from autotarget.businesses.models import Business, Profile, StepRun
from tests.businesses.test_profile_form import ORIGINAL


@pytest.fixture
def owner(client):
    user = User.objects.create(username="owner")
    client.force_login(user)
    return user


@pytest.fixture
def business(owner):
    return Business.objects.create(user=owner, site_url="https://nebo.salon/")


@pytest.mark.django_db
def test_guest_sees_the_landing_and_the_cabinet_stays_closed(client):
    page = client.get(reverse("business_list")).content.decode()
    assert "Реклама в Яндексе по адресу вашего сайта" in page and f'href="{reverse("login")}"' in page
    for name in ("site_how", "site_budget", "site_faq"):
        assert client.get(reverse(name)).status_code == 200
    login = client.get(reverse("login")).content.decode()
    assert reverse("yandex_start") in login and "Войти с Яндекс ID" in login
    assert client.get(reverse("business_new")).url.startswith(reverse("login"))


@pytest.mark.django_db
def test_signed_in_owner_gets_the_cabinet_not_the_landing(client, owner):
    client.force_login(owner)
    assert "по адресу вашего сайта" not in client.get(reverse("business_list")).content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("address", ["salon.ru", "vk.ru/kovrikkomp"])
def test_new_business_normalizes_url_and_queues_research(client, owner, address):
    from autotarget.accounts.models import AdAccount

    account = AdAccount.objects.create(user=owner, login="owner", access_token="t")
    page = client.get(reverse("business_new")).content.decode()
    assert "В каком кабинете" not in page  # one account: no question
    response = client.post(reverse("business_new"), {"site_url": address, "ad_account": account.pk, "budget": "30000"})
    business = Business.objects.get()
    assert response.url == reverse("business_detail", args=[business.pk])
    assert business.site_url == f"https://{address}" and business.user == owner and business.ad_account == account
    assert ProcrastinateJob.objects.filter(task_name__endswith="research_business").count() == 1


@pytest.mark.django_db
def test_several_accounts_owner_chooses_and_cannot_use_a_strangers(client, owner):
    from autotarget.accounts.models import AdAccount

    AdAccount.objects.create(user=owner, login="first", access_token="t")
    second = AdAccount.objects.create(user=owner, login="second", access_token="t")
    strangers = AdAccount.objects.create(user=User.objects.create(username="x"), login="x", access_token="t")
    assert "В каком кабинете" in client.get(reverse("business_new")).content.decode()
    client.post(reverse("business_new"), {"site_url": "a.ru", "ad_account": strangers.pk, "budget": "30000"})
    assert not Business.objects.exists()
    client.post(reverse("business_new"), {"site_url": "a.ru", "ad_account": second.pk, "budget": "30000"})
    assert Business.objects.get().ad_account == second


@pytest.mark.django_db
def test_other_users_business_is_not_visible(client, owner):
    business = Business.objects.create(user=User.objects.create(username="x"), site_url="https://x.ru")
    assert client.get(reverse("business_detail", args=[business.pk])).status_code == 404


@pytest.mark.django_db
def test_progress_shows_steps_then_redirects_when_profile_is_ready(client, business):
    StepRun.objects.create(business=business, step="collect", inputs_hash="h", status=StepRun.Status.RUNNING)
    response = client.get(reverse("business_progress", args=[business.pk]))
    assert "Изучаем сайт" in response.content.decode()

    business.stage = Business.Stage.PROFILE
    business.save()
    response = client.get(reverse("business_progress", args=[business.pk]))
    assert response["HX-Redirect"] == reverse("business_detail", args=[business.pk])


@pytest.mark.django_db
def test_waiting_screen_fills_ad_cards_as_the_pipeline_learns(client, business, with_params):
    from autotarget.campaigns.models import AdDraft

    url = reverse("business_progress", args=[business.pk])
    business.stage = Business.Stage.COLLECTING
    business.save()
    page = client.get(url).content.decode()  # studying the site: the profile comes next, not ads
    assert "Здесь появится профиль вашего бизнеса" in page and 'data-state="blank"' not in page

    Profile.objects.create(business=business, version=1, data={"services": [{"name": "Маникюр"}, {"name": "Педикюр"}]})
    business.stage = Business.Stage.SEMANTICS
    business.save()
    page = client.get(url).content.decode()
    assert page.count('data-state="named"') == 2 and "Педикюр" in page

    business.clusters.update(is_selected=True)
    nails = business.clusters.get(name="Маникюр")
    AdDraft.objects.create(cluster=nails, titles=["Маникюр от 900 ₽"], texts=["Запишитесь онлайн"])
    business.stage = Business.Stage.ADS
    business.save()
    page = client.get(url).content.decode()
    assert 'data-state="ready"' in page and "Маникюр от 900 ₽" in page and "nebo.salon" in page
    assert "готово 1 из 2" in page


@pytest.mark.django_db
def test_failed_step_offers_retry(client, business):
    StepRun.objects.create(business=business, step="collect", inputs_hash="h", status=StepRun.Status.FAILED)
    page = client.get(reverse("business_detail", args=[business.pk])).content.decode()
    assert "Попробовать снова" in page
    client.post(reverse("business_retry", args=[business.pk]))
    assert ProcrastinateJob.objects.filter(task_name__endswith="research_business").exists()


@pytest.mark.django_db
def test_profile_review_saves_new_version_and_moves_on(client, business):
    business.stage = Business.Stage.PROFILE
    business.save()
    Profile.objects.create(business=business, version=1, data=ORIGINAL)

    page = client.get(reverse("business_profile", args=[business.pk])).content.decode()
    assert "Проверьте описание бизнеса" in page and "проверьте" in page

    response = client.post(
        reverse("business_profile", args=[business.pk]),
        {
            "name": "НЕБО",
            "activity": "Маникюр",
            "city": "Екатеринбург",
            "service_area": "В салоне",
            "services-count": "1",
            "services-0-text": "Маникюр",
            "services-0-keep": "on",
            "not_offered-count": "0",
            "advantages-count": "0",
            "audience-count": "0",
            "act": "next",
        },
    )
    assert response.url == reverse("business_detail", args=[business.pk])
    business.refresh_from_db()
    assert business.stage == Business.Stage.SEMANTICS
    latest = business.profiles.first()
    assert latest.version == 2 and latest.edited_by_user


@pytest.mark.django_db
def test_healthz(client):
    assert client.get("/healthz").content == b"ok"


@pytest.fixture
def with_params(business):
    from autotarget.semantics.models import Cluster, NegativeKeyword, Query

    business.stage = Business.Stage.PARAMETERS
    business.ad_settings = {
        "regions": [{"id": 54, "name": "Екатеринбург"}],
        "region_options": [{"id": 54, "name": "Екатеринбург"}],
        "placements": {"network": False, "maps": True},
        "schedule": {"mode": "always", "from": 9, "to": 21},
        "goal": None,
        "budget": "30000",
        "start": "2030-01-01",
        "end": "2030-01-30",
        "excluded_groups": [],
    }
    business.save()
    forecast = {
        "service": "Маникюр",
        "phrases": 1,
        "shows": 900,
        "clicks": 60,
        "budget": "20000",
        "budget_max": "25000",
    }
    nails = Cluster.objects.create(business=business, name="Маникюр", forecast=forecast, priority=0.003)
    Cluster.objects.create(
        business=business,
        name="Педикюр",
        priority=0.001,
        forecast={**forecast, "service": "Педикюр", "budget": "40000"},
    )
    Query.objects.create(
        business=business, cluster=nails, phrase="маникюр цена", frequency=400, source="wordstat", label="relevant"
    )
    NegativeKeyword.objects.create(business=business, phrase="плитки", source=NegativeKeyword.Source.LLM)
    return business


@pytest.mark.django_db
def test_params_screen_shows_groups_with_budget_selection(client, with_params):
    page = client.get(reverse("business_params", args=[with_params.pk])).content.decode()
    assert "Реклама и бюджет" in page and "Маникюр" in page and "маникюр цена" in page
    assert "в рекламе" in page and "не хватает бюджета" in page


@pytest.mark.django_db
def test_budget_change_reselects_groups_without_saving(client, with_params):
    nails, pedicure = with_params.clusters.order_by("pk")
    data = {"budget": "100000", "end": "2030-01-30", f"group-{nails.pk}": "on", f"group-{pedicure.pk}": "on"}
    fragment = client.post(reverse("business_params_groups", args=[with_params.pk]), data).content.decode()
    assert fragment.count("в рекламе") == 2
    with_params.refresh_from_db()
    assert with_params.ad_settings["budget"] == "30000"


@pytest.mark.django_db
def test_params_submit_saves_choices_negatives_and_selection(client, with_params):
    nails, pedicure = with_params.clusters.order_by("pk")
    response = client.post(
        reverse("business_params", args=[with_params.pk]),
        {
            "region": "54",
            "maps": "on",
            "schedule": "always",
            "budget": "30000",
            "end": "2030-01-30",
            f"group-{nails.pk}": "on",
            "negatives": "плитки\nБесплатно\n",
            "act": "next",
        },
    )
    assert response.url == reverse("business_detail", args=[with_params.pk])
    with_params.refresh_from_db()
    assert with_params.stage == Business.Stage.ADS
    assert ProcrastinateJob.objects.filter(task_name__endswith="ads_business").exists()
    assert with_params.ad_settings["excluded_groups"] == ["Педикюр"]
    assert sorted(with_params.negative_keywords.values_list("phrase", "source")) == [
        ("бесплатно", "user"),
        ("плитки", "llm"),
    ]
    nails.refresh_from_db()
    pedicure.refresh_from_db()
    assert nails.is_selected and not pedicure.is_selected


@pytest.mark.django_db
def test_params_submit_with_too_small_budget_shows_error(client, with_params):
    page = client.post(
        reverse("business_params", args=[with_params.pk]), {"region": "54", "budget": "100", "end": "2030-01-30"}
    ).content.decode()
    assert "Минимальный бюджет" in page


@pytest.mark.django_db
def test_preview_shows_plan_and_saves_owner_edits(client, with_params):
    from autotarget.campaigns.models import AdDraft

    nails = with_params.clusters.get(name="Маникюр")
    nails.is_selected, nails.keywords = True, ["маникюр цена"]
    nails.save()
    draft = AdDraft.objects.create(cluster=nails, titles=["Маникюр от 900 ₽"], texts=["Запишитесь онлайн"])
    with_params.stage = Business.Stage.PREVIEW
    with_params.ad_settings = {
        **with_params.ad_settings,
        "callouts": ["Онлайн-запись"],
        "photos": [{"url": "https://x/a.jpg"}, {"url": "https://x/b.jpg"}],
    }
    with_params.save()
    with_params.clusters.exclude(pk=nails.pk).update(is_selected=False)
    page = client.get(reverse("business_preview", args=[with_params.pk])).content.decode()
    assert (
        "Проверка и запуск" in page and "Маникюр" in page and "Маникюр от 900 ₽" not in page
    )  # the ads live on step 2
    url = reverse("business_params", args=[with_params.pk])
    page = client.get(url).content.decode()
    assert "Маникюр от 900 ₽" in page and "Учёт заявок" in page

    page = client.post(
        url, _params_post(with_params, **{f"ad-{draft.pk}-titles": ["Лучший маникюр"], f"ad-{draft.pk}-texts": ["Ок"]})
    )
    assert "превосходная" in page.content.decode()

    client.post(
        url,
        {
            **_params_post(with_params),
            f"ad-{draft.pk}-titles": ["Маникюр от 700 ₽", ""],
            f"ad-{draft.pk}-texts": ["Запишитесь"],
            "callout": ["Парковка", ""],
            "photos-form": "1",
            "photo-on": ["https://x/b.jpg"],
            "photo-groups-1": ["маникюр"],
        },
    )
    draft.refresh_from_db()
    with_params.refresh_from_db()
    assert draft.titles == ["Маникюр от 700 ₽"] and draft.edited_by_user
    assert with_params.ad_settings["callouts"] == ["Парковка"]
    assert with_params.ad_settings["photos"] == [  # unchecked is switched off, not dropped
        {"url": "https://x/a.jpg", "enabled": False, "groups": [], "owner": True},  # changed: the owner's now
        {"url": "https://x/b.jpg", "enabled": True, "groups": ["маникюр"], "owner": True},
    ]


@pytest.mark.django_db
def test_tracking_page_offers_to_create_and_queues_setup(client, business):
    from autotarget.accounts.models import AdAccount

    business.ad_account = AdAccount.objects.create(user=business.user, login="o", access_token="t", metrika=[])
    business.save()
    page = client.get(reverse("business_tracking", args=[business.pk])).content.decode()
    assert "Подключить Метрику" in page
    client.post(reverse("business_tracking", args=[business.pk]))
    assert ProcrastinateJob.objects.filter(task_name__endswith="setup_tracking").exists()


@pytest.mark.django_db
def test_tracking_page_shows_code_until_metrika_sees_it(client, business):
    from autotarget.accounts.models import AdAccount

    metrika = [
        {
            "id": 5,
            "name": "НЕБО",
            "site": "nebo.salon",
            "code_status": "CS_NOT_FOUND",
            "goals": [{"id": 1, "name": "Звонок с сайта", "type": "phone", "is_auto": False}],
        }
    ]
    business.ad_account = AdAccount.objects.create(user=business.user, login="o", access_token="t", metrika=metrika)
    business.ad_settings = {"tracking": {"counter_id": 5, "code": "<script>ym(5)</script>"}}
    business.save()
    page = client.get(reverse("business_tracking", args=[business.pk])).content.decode()
    assert "код пока не найден" in page and "ym(5)" in page and "Tilda" in page


@pytest.mark.django_db
def test_create_is_disabled_until_advertiser_data_and_form_queues_update(client, with_params):
    with_params.stage = Business.Stage.PREVIEW
    with_params.save()
    url = reverse("business_preview", args=[with_params.pk])
    assert 'title="Сначала укажите данные для маркировки"' in client.get(url).content.decode()

    client.post(reverse("business_advertiser", args=[with_params.pk]), {"kind": "legal", "inn": "123", "name": "ООО"})
    assert not ProcrastinateJob.objects.filter(task_name__endswith="set_advertiser").exists()
    client.post(
        reverse("business_advertiser", args=[with_params.pk]),
        {"kind": "legal", "inn": "7707083893", "name": "ООО Ромашка"},
    )
    job = ProcrastinateJob.objects.get(task_name__endswith="set_advertiser")
    assert job.args == {"business_id": with_params.pk, "kind": "legal", "inn": "7707083893", "name": "ООО Ромашка"}

    with_params.ad_settings = {
        **with_params.ad_settings,
        "advertiser": {"kind": "legal", "inn": "7707083893", "name": "ООО Ромашка"},
    }
    with_params.save()
    page = client.get(url).content.decode()
    assert "ООО Ромашка, ИНН 7707083893" in page and "Сначала укажите" not in page


@pytest.mark.django_db
@pytest.mark.parametrize(
    "stage,task",
    [
        ("collecting", "research_business"),
        ("semantics", "semantics_business"),
        ("ads", "ads_business"),
        ("creating", "create_campaign"),
    ],
)
def test_retry_repeats_the_step_that_failed(client, business, stage, task):
    from datetime import date

    from autotarget.campaigns.models import Plan

    business.stage = stage
    business.save()
    Plan.objects.create(
        business=business,
        version=1,
        snapshot={},
        summary="",
        budget_limit=1,
        period_start=date(2030, 1, 1),
        period_end=date(2030, 1, 2),
    )
    client.post(reverse("business_retry", args=[business.pk]))
    queued = ProcrastinateJob.objects.exclude(task_name__endswith="check_site")  # the site check goes along
    assert list(queued.values_list("task_name", flat=True)) == [f"autotarget.{_module(task)}.{task}"]


def _module(task):
    return {
        "research_business": "businesses.tasks",
        "semantics_business": "semantics.tasks",
        "ads_business": "campaigns.tasks",
        "create_campaign": "campaigns.tasks",
    }[task]


@pytest.mark.django_db
def test_profile_warns_when_the_site_was_not_read(client, business):
    business.stage = Business.Stage.PROFILE
    business.save()
    Profile.objects.create(
        business=business, version=1, data={**ORIGINAL, "site_read": False, "blocked_by_robots": True}
    )
    page = client.get(reverse("business_profile", args=[business.pk])).content.decode()
    assert "закрыт для автоматического чтения" in page


@pytest.mark.django_db
def test_home_shows_empty_state_then_cards(client, owner):
    assert "Запустим рекламу в Яндексе" in client.get(reverse("business_list")).content.decode()
    Business.objects.create(user=owner, site_url="https://nebo.salon/", name="НЕБО", stage=Business.Stage.PROFILE)
    page = client.get(reverse("business_list")).content.decode()
    assert "НЕБО" in page and "Проверить описание" in page


@pytest.mark.django_db
def test_quick_mode_asks_budget_and_keeps_the_answers(client, owner):
    from autotarget.accounts.models import AdAccount

    account = AdAccount.objects.create(user=owner, login="owner", access_token="t")
    form = {"site_url": "salon.ru", "ad_account": account.pk, "mode": "auto", "city": "Казань", "result": "call"}
    page = client.post(reverse("business_new"), {**form, "budget": "1000"}).content.decode()
    assert "На этот срок — от 1500 ₽" in page and not Business.objects.exists()  # a month: 50 ₽ a day

    client.post(reverse("business_new"), {**form, "budget": "40000", "period": "7"})
    business = Business.objects.get()
    assert business.mode == Business.Mode.AUTO
    start, end = date.fromisoformat(business.brief["start"]), date.fromisoformat(business.brief["end"])
    assert start == date.today() + timedelta(days=1) and (end - start).days == 6
    assert business.brief["budget"] == "40000" and business.brief["result"] == "call"


@pytest.mark.django_db
def test_expert_mode_asks_the_same_and_checks_own_dates(client, owner):
    from autotarget.accounts.models import AdAccount

    account = AdAccount.objects.create(user=owner, login="owner", access_token="t")
    form = {"site_url": "salon.ru", "ad_account": account.pk, "mode": "expert", "budget": "30000", "period": "custom"}
    today = date.today()
    page = client.post(reverse("business_new"), {**form, "start": today, "end": today + timedelta(days=120)})
    assert "Срок — от 2 до 90 дней" in page.content.decode() and not Business.objects.exists()
    client.post(reverse("business_new"), {**form, "start": today, "end": today + timedelta(days=9)})
    assert Business.objects.get().brief["end"] == (today + timedelta(days=9)).isoformat()


@pytest.mark.django_db
def test_ads_are_shown_on_step_two_and_the_check_waits_for_all_of_them(client, written):
    from autotarget.campaigns.models import AdDraft

    business, _ = written
    assert client.get(reverse("business_detail", args=[business.pk])).url == reverse(
        "business_params", args=[business.pk]
    )
    url = reverse("business_params", args=[business.pk])
    pedicure = business.clusters.get(name="Педикюр")
    pedicure.keywords = ["педикюр"]
    pedicure.save()

    # a new service: its ad is written at once; until then no check and no simulation
    client.post(url, _params_post(business, budget="100000", act="save", **{f"group-{pedicure.pk}": "on"}))
    assert ProcrastinateJob.objects.filter(task_name__endswith="ads_business").count() == 1
    page = client.get(url).content.decode()
    assert "Пишем объявления для" in page and "Педикюр" in page and "Дождитесь объявлений" in page
    assert client.get(reverse("business_preview", args=[business.pk])).url == url
    assert client.post(reverse("business_simulate", args=[business.pk])).url == url
    response = client.post(url, _params_post(business, budget="100000", act="next", **{f"group-{pedicure.pk}": "on"}))
    assert response.url == url

    AdDraft.objects.create(cluster=pedicure, titles=["Педикюр"], texts=["Текст"])
    response = client.post(url, _params_post(business, budget="100000", act="next", **{f"group-{pedicure.pk}": "on"}))
    assert response.url == reverse("business_preview", args=[business.pk])
    business.refresh_from_db()
    assert business.ad_settings["reviewed"]
    assert client.get(reverse("business_detail", args=[business.pk])).url == response.url


@pytest.mark.django_db
def test_create_needs_marking_data(client, written):
    business, _ = written
    business.ad_settings = {**business.ad_settings, "reviewed": True}
    business.save()
    page = client.get(reverse("business_preview", args=[business.pk])).content.decode()
    assert "Сначала укажите данные для маркировки" in page and "Без этого кампанию в Директе не создать" in page
    response = client.post(reverse("business_create", args=[business.pk]))
    assert response.url.endswith("#advertiser")
    business.refresh_from_db()
    assert business.stage == Business.Stage.PREVIEW


@pytest.mark.django_db
def test_the_owner_chooses_which_directory_points_to_advertise(client, business):
    points = [
        {
            "id": 1,
            "name": "Небо",
            "city": "Екатеринбург",
            "address": "улица Кузнецова, 2Б",
            "phone": "",
            "rubric": "",
            "url": "",
            "checked": True,
            "main": True,
        },
        {
            "id": 2,
            "name": "Небо",
            "city": "Москва",
            "address": "Ереванская улица, 24",
            "phone": "",
            "rubric": "",
            "url": "",
            "checked": False,
            "main": False,
        },
    ]
    business.stage = Business.Stage.PROFILE
    business.save()
    Profile.objects.create(business=business, version=1, data={**ORIGINAL, "organizations": points})
    page = client.get(reverse("business_profile", args=[business.pk])).content.decode()
    assert "Ереванская улица, 24" in page and "возможно, не ваша" in page

    client.post(
        reverse("business_profile", args=[business.pk]),
        {
            "name": "НЕБО",
            "activity": "Маникюр",
            "city": "Москва",
            "service_area": "В салоне",
            "services-count": "1",
            "services-0-text": "Маникюр",
            "services-0-keep": "on",
            "not_offered-count": "0",
            "advantages-count": "0",
            "audience-count": "0",
            "point-2": "on",
        },
    )
    saved = business.profiles.first().data["organizations"]
    assert [(p["id"], p["checked"], p["main"]) for p in saved] == [(1, False, False), (2, True, True)]


@pytest.mark.django_db
def test_mode_switch_any_time_simple_on_parameters_lets_the_service_decide(client, business):
    from procrastinate.contrib.django.models import ProcrastinateJob

    from autotarget.semantics.models import Cluster

    settings = {"budget": "30000", "start": "2026-11-25", "end": "2026-12-24", "placements": {"network": False}}
    business.stage, business.mode, business.ad_settings = Business.Stage.PARAMETERS, Business.Mode.EXPERT, settings
    business.save()
    forecast = {"service": "маникюр", "phrases": 5, "shows": 900, "clicks": 60, "budget": "6000", "budget_max": "9000"}
    Cluster.objects.create(business=business, name="маникюр", forecast=forecast)
    url = reverse("business_mode", args=[business.pk])

    response = client.post(url, {"mode": "auto", "next": "/b/1/params/"})
    business.refresh_from_db()
    assert response.url == "/b/1/params/" and business.mode == Business.Mode.AUTO
    assert business.stage == Business.Stage.ADS and business.clusters.get().is_selected
    assert ProcrastinateJob.objects.filter(task_name__endswith="ads_business").exists()

    client.post(url, {"mode": "expert", "next": "https://evil.example/"})
    business.refresh_from_db()
    assert business.mode == Business.Mode.EXPERT and business.stage == Business.Stage.ADS  # nothing recomputed


# --- wizard: save vs next, stale notice, history, modes, region --------------------------------------------------


def _profile_post(**extra):
    """The profile form as the browser sends it: Маникюр kept, «Курсы» deleted by the bin."""
    return {
        "name": "НЕБО",
        "activity": "Маникюр",
        "city": "Екатеринбург",
        "service_area": "В салоне",
        "services-count": "2",
        "services-0-text": "Маникюр",
        "services-0-price": "от 900 ₽",
        "services-0-keep": "on",
        "services-1-text": "Курсы",
        "services-1-keep": "",
        "not_offered-count": "1",
        "not_offered-0-text": "Выезд на дом",
        "not_offered-0-keep": "on",
        "advantages-count": "1",
        "advantages-0-text": "9 лет работы",
        "advantages-0-keep": "on",
        "audience-count": "0",
        **extra,
    }


def _semantic_jobs():
    return ProcrastinateJob.objects.filter(task_name__endswith="semantics_business")


@pytest.fixture
def with_profile(business):
    business.stage = Business.Stage.PROFILE
    business.save()
    Profile.objects.create(business=business, version=1, data=ORIGINAL)
    return business


@pytest.mark.django_db
@pytest.mark.parametrize("extra", [{}, {"act": "save"}])  # a bare submit is what Enter in a field sends
def test_profile_save_stays_on_the_step_and_starts_nothing(client, with_profile, extra):
    response = client.post(reverse("business_profile", args=[with_profile.pk]), _profile_post(**extra))
    assert response.url == reverse("business_profile", args=[with_profile.pk])
    with_profile.refresh_from_db()
    assert with_profile.stage == Business.Stage.PROFILE and with_profile.name == "НЕБО"
    assert with_profile.profiles.first().version == 2  # the services edit is kept
    assert not _semantic_jobs().exists()


@pytest.mark.django_db
def test_profile_without_changes_does_not_add_a_version(client, with_profile):
    from autotarget.businesses.profile_form import ProfileEditor

    data = ProfileEditor.from_data(ORIGINAL)
    post = _profile_post(
        **{"services-1-keep": "on", "city": "Екатеринбург", "not_offered-0-text": "Выезд на дом", "activity": "Маникюр"}
    )
    post["act"] = "save"
    client.post(reverse("business_profile", args=[with_profile.pk]), post)
    assert with_profile.profiles.count() == 2  # first save: owner confirmed the assumptions → one new version
    client.post(reverse("business_profile", args=[with_profile.pk]), post)
    assert with_profile.profiles.count() == 2 and data


@pytest.mark.django_db
def test_profile_next_starts_the_search_only_on_the_first_pass(client, with_profile):
    client.post(reverse("business_profile", args=[with_profile.pk]), _profile_post(act="next"))
    with_profile.refresh_from_db()
    assert with_profile.stage == Business.Stage.SEMANTICS and _semantic_jobs().count() == 1

    # later, from the preview: «Дальше» just goes on, whatever was changed
    ProcrastinateJob.objects.all().delete()
    with_profile.stage = Business.Stage.PREVIEW
    with_profile.save()
    client.post(
        reverse("business_profile", args=[with_profile.pk]), _profile_post(act="next", **{"services-0-text": "Гель"})
    )
    with_profile.refresh_from_db()
    assert with_profile.stage == Business.Stage.PREVIEW and not _semantic_jobs().exists()


@pytest.mark.django_db
def test_changes_that_matter_mark_data_stale_and_only_the_button_recomputes(client, with_profile):
    with_profile.stage = Business.Stage.PARAMETERS
    with_profile.save()
    url = reverse("business_profile", args=[with_profile.pk])
    base = _profile_post(act="save", **{"services-1-keep": "on", "services-1-text": "Курсы"})

    client.post(
        url,
        {
            **base,
            "name": "Другое название",
            "audience-count": "1",
            "audience-0-text": "студенты",
            "audience-0-keep": "on",
        },
    )
    with_profile.refresh_from_db()
    assert with_profile.stale == ""  # name and clients do not change what is generated

    client.post(url, {**base, "services-count": "3", "services-2-text": "Педикюр", "services-2-keep": "on"})
    with_profile.refresh_from_db()
    assert with_profile.stale == "queries" and with_profile.stage == Business.Stage.PARAMETERS
    assert not _semantic_jobs().exists()
    page = client.get(url).content.decode()
    assert "Данные изменились" in page and "запросы и объявления" in page and ">Обновить<" in page.replace("</svg>", "")

    client.post(reverse("business_refresh", args=[with_profile.pk]))
    with_profile.refresh_from_db()
    assert with_profile.stale == "" and with_profile.stage == Business.Stage.SEMANTICS and _semantic_jobs().count() == 1


@pytest.mark.django_db
def test_enter_in_a_field_is_the_save_button_not_next(client, with_profile):
    page = client.get(reverse("business_profile", args=[with_profile.pk])).content.decode()
    assert page.index('name="act" value="save"') < page.index('name="act" value="next"')


@pytest.mark.django_db
def test_profile_form_has_no_empty_inputs_only_add_buttons(client, with_profile):
    page = client.get(reverse("business_profile", args=[with_profile.pk])).content.decode()
    assert "{#" not in page and "{%" not in page  # a multi-line {# #} comment would leak into the page
    assert "Добавить услугу" in page and "Добавить преимущество" in page
    assert 'name="services-2-text"' not in page and 'name="services-count" value="2"' in page


@pytest.mark.django_db
def test_profile_history_lists_versions_and_rollback_appends_a_new_one(client, with_profile):
    url = reverse("business_profile", args=[with_profile.pk])
    client.post(
        url, _profile_post(act="save", **{"services-count": "3", "services-2-text": "Педикюр", "services-2-keep": "on"})
    )
    with_profile.stage = Business.Stage.PARAMETERS
    with_profile.save()

    panel = client.get(reverse("business_history", args=[with_profile.pk, "profile"])).content.decode()
    assert "Сервис составил описание по сайту" in panel and "Вы изменили описание" in panel
    assert "Добавлено (услуги): «Педикюр»" in panel and panel.count(">Вернуть эту версию<") == 1  # not the current one

    first = with_profile.profiles.get(version=1)
    latest = with_profile.profiles.first()
    response = client.post(
        reverse("business_history_restore", args=[with_profile.pk, "profile", first.pk]), {"back": url}
    )
    assert response.url == url
    versions = list(with_profile.profiles.order_by("version"))
    assert [v.version for v in versions] == [1, 2, 3] and versions[2].data == first.data  # appended, nothing lost
    assert versions[2].restored_from == 1 and versions[1].pk == latest.pk and versions[1].data != first.data
    with_profile.refresh_from_db()
    assert with_profile.stale == "queries"  # the rollback removed a service the queries were built for
    assert (
        "Вы вернули версию"
        in client.get(reverse("business_history", args=[with_profile.pk, "profile"])).content.decode()
    )


@pytest.fixture
def written(with_params):
    """A business at the preview with a written ad for «Маникюр»."""
    from autotarget.campaigns.models import AdDraft

    nails = with_params.clusters.get(name="Маникюр")
    nails.is_selected, nails.keywords = True, ["маникюр цена"]
    nails.save()
    draft = AdDraft.objects.create(cluster=nails, titles=["Маникюр от 900 ₽"], texts=["Запишитесь онлайн"])
    with_params.stage = Business.Stage.PREVIEW
    with_params.ad_settings = {**with_params.ad_settings, "excluded_groups": ["Педикюр"], "photos": []}
    with_params.save()
    return with_params, draft


def _params_post(business, **extra):
    nails = business.clusters.get(name="Маникюр")
    return {
        "region": "54",
        "maps": "on",
        "schedule": "always",
        "budget": "30000",
        "end": "2030-01-30",
        f"group-{nails.pk}": "on",
        **extra,
    }


@pytest.mark.django_db
def test_params_save_stays_and_next_goes_on_only_first_time(client, with_params):
    url = reverse("business_params", args=[with_params.pk])
    response = client.post(url, _params_post(with_params, act="save"))
    assert response.url == url
    with_params.refresh_from_db()
    assert with_params.stage == Business.Stage.PARAMETERS
    assert not ProcrastinateJob.objects.filter(task_name__endswith="ads_business").exists()


@pytest.mark.django_db
def test_params_change_after_ads_exist_writes_missing_ads(client, written):
    business, draft = written
    url = reverse("business_params", args=[business.pk])

    # same groups, new budget: the ads are all there — just saved
    client.post(url, _params_post(business, budget="40000", act="save"))
    business.refresh_from_db()
    assert (
        business.stage == Business.Stage.PREVIEW and business.stale == "" and business.ad_settings["budget"] == "40000"
    )

    # one more service switched on: its ad is missing → notice, no job
    pedicure = business.clusters.get(name="Педикюр")
    client.post(url, _params_post(business, budget="100000", act="save", **{f"group-{pedicure.pk}": "on"}))
    business.refresh_from_db()
    assert business.stale == "" and business.stage == Business.Stage.PREVIEW  # written right away, no notice
    assert ProcrastinateJob.objects.filter(task_name__endswith="ads_business").count() == 1
    assert "Пишем объявления для" in client.get(url).content.decode()


@pytest.mark.django_db
def test_new_region_after_ads_exist_marks_queries_stale(client, written):
    business, _ = written
    business.ad_settings = {
        **business.ad_settings,
        "region_options": [*business.ad_settings["region_options"], {"id": 225, "name": "Вся Россия"}],
    }
    business.save()
    client.post(reverse("business_params", args=[business.pk]), _params_post(business, region="225", act="save"))
    business.refresh_from_db()
    # no new search forced: a quick recheck runs, the owner may still go on
    assert business.stale == "recheck" and business.ad_settings["regions"][0]["id"] == 225
    assert ProcrastinateJob.objects.filter(task_name__endswith="recheck_region").count() == 1
    assert (
        "Пересчитываем прогноз под выбранные места: Вся Россия"
        in client.get(reverse("business_params", args=[business.pk])).content.decode()
    )
    business.stale = "region"
    business.save()
    page = client.get(reverse("business_params", args=[business.pk])).content.decode()
    assert "Оставить как есть" in page and "Дождитесь объявлений" not in page
    client.post(reverse("business_refresh", args=[business.pk]), {"act": "keep"})
    business.refresh_from_db()
    assert business.stale == "" and _semantic_jobs().count() == 0


@pytest.mark.django_db
def test_simple_mode_folds_details_expert_shows_all_and_nothing_is_lost(client, with_params):
    url = reverse("business_params", args=[with_params.pk])
    page = client.get(url).content.decode()  # simple is the default
    assert "Подробные настройки — мы выбрали сами" in page
    assert 'name="network"' in page and 'name="negatives"' in page  # still in the form: saving does not drop them
    assert page.index("Подробные настройки") < page.index('name="network"')
    with_params.mode = Business.Mode.EXPERT
    with_params.save()
    page = client.get(url).content.decode()
    assert "Подробные настройки — мы выбрали сами" not in page and 'name="network"' in page


@pytest.mark.django_db
def test_preview_edits_removing_a_title_by_the_bin_and_history_of_ads(client, written):
    from autotarget.campaigns.models import AdDraft, AdDraftVersion

    business, draft = written
    draft.titles = ["Маникюр от 900 ₽", "Маникюр рядом"]
    draft.save()
    url = reverse("business_params", args=[business.pk])
    client.post(
        url,
        _params_post(
            business, **{f"ad-{draft.pk}-titles": ["Маникюр от 900 ₽"], f"ad-{draft.pk}-texts": ["Запишитесь онлайн"]}
        ),
    )
    draft = AdDraft.objects.get(pk=draft.pk)
    assert draft.titles == ["Маникюр от 900 ₽"]  # the removed row was not sent, so it is gone

    client.post(
        url,
        _params_post(business, **{f"ad-{draft.pk}-titles": ["Маникюр 700 ₽"], f"ad-{draft.pk}-texts": ["Запишитесь"]}),
    )
    versions = list(AdDraftVersion.objects.filter(business=business).order_by("pk"))
    assert [v.source for v in versions] == ["generated", "user", "user"]  # the baseline is kept before the first edit
    assert versions[0].titles == ["Маникюр от 900 ₽", "Маникюр рядом"]

    panel = client.get(reverse("business_history", args=[business.pk, "ads"])).content.decode()
    assert "Вы изменили текст" in panel and panel.count(">Вернуть эту версию<") == 2

    client.post(reverse("business_history_restore", args=[business.pk, "ads", versions[0].pk]))
    draft.refresh_from_db()
    assert draft.titles == ["Маникюр от 900 ₽", "Маникюр рядом"]
    after = list(AdDraftVersion.objects.filter(business=business).order_by("pk"))
    assert len(after) == 4 and after[-1].source == "rollback"  # only appended


@pytest.mark.django_db
def test_history_belongs_to_the_owner(client, owner):
    other = Business.objects.create(user=User.objects.create(username="x"), site_url="https://x.ru")
    assert client.get(reverse("business_history", args=[other.pk, "profile"])).status_code == 404
    assert client.post(reverse("business_refresh", args=[other.pk])).status_code == 404


@pytest.mark.django_db
def test_wizard_bar_on_every_step_has_save_and_one_main_button(client, with_params, written):
    business, _ = written
    page = client.get(reverse("business_params", args=[business.pk])).content.decode()
    assert (
        'class="wizbar"' in page and "data-save" in page and "История" in page and "Дальше: проверка и запуск" in page
    )
    business.ad_settings = {**business.ad_settings, "reviewed": True}
    business.save()
    page = client.get(reverse("business_preview", args=[business.pk])).content.decode()
    assert 'class="wizbar"' in page and 'class="save" data-save' not in page and 'form="create-form"' in page


@pytest.mark.django_db
def test_no_city_means_all_of_russia_and_the_page_says_why(client, written):
    business, _ = written
    business.ad_settings = {
        **business.ad_settings,
        "regions": [],
        "region_options": [],
    }  # nothing came out of the lookup
    business.brief = {"city": "", "budget": "300", "result": "visit"}
    business.save()
    Profile.objects.create(
        business=business, version=1, data={"service_area": {"text": "Онлайн-сервис", "source": "owner"}}
    )
    page = client.get(reverse("business_params", args=[business.pk])).content.decode()
    assert 'name="region" value="225"' in page
    assert "вы работаете онлайн" in page and "Вся Россия" in page


def test_defaults_without_region_options_fall_back_to_all_of_russia():
    from datetime import date
    from decimal import Decimal

    from autotarget.businesses import ad_settings

    settings = ad_settings.defaults({}, [], [], "https://x.ru", Decimal(1000), date(2030, 1, 1))
    assert settings["regions"] == [ad_settings.RUSSIA] and ad_settings.current_region({}) == ad_settings.RUSSIA


@pytest.mark.django_db
def test_sidebar_shows_the_account_balance_without_clicks(client, owner):
    from decimal import Decimal

    from autotarget.accounts.models import AdAccount

    account = AdAccount.objects.create(user=owner, login="shop-direct", access_token="t")
    page = client.get(reverse("business_list")).content.decode()
    assert "shop-direct" in page and "acc-balance" not in page  # unknown balance: no number
    account.balance = Decimal("12345")
    account.save()
    page = client.get(reverse("business_list")).content.decode()
    assert "acc-balance" in page and "12" in page.split("acc-balance")[1][:40]


@pytest.mark.django_db
def test_budget_hint_is_plain(client, owner):
    from autotarget.accounts.models import AdAccount

    AdAccount.objects.create(user=owner, login="o", access_token="t")
    page = client.get(reverse("business_list")).content.decode()
    assert "Больше этой суммы не потратим" in page and "1 500" not in page


@pytest.mark.django_db
def test_params_save_without_changes_keeps_selected_groups(client, written):
    business, _ = written
    url = reverse("business_params", args=[business.pk])
    form = _params_post(business, budget="30000", act="save")
    client.post(url, form)  # settles the saved form
    business.clusters.update(is_selected=True)  # a state the recompute would not repeat: Педикюр is excluded

    client.post(url, form)  # «Save» without edits
    assert all(business.clusters.values_list("is_selected", flat=True))

    client.post(url, {**form, "budget": "31000"})  # the budget changed: the choice is redone
    assert dict(business.clusters.values_list("name", "is_selected"))["Педикюр"] is False


@pytest.mark.django_db
def test_home_marks_a_campaign_with_a_problem_and_says_why_requests_are_missing(client, business):
    from autotarget.campaigns.models import PlatformObject

    business.stage = Business.Stage.LAUNCHED
    business.ad_settings = {"start": "2030-01-01", "end": "2099-01-01", "budget": "3000"}
    business.save()
    PlatformObject.objects.create(
        business=business, kind="campaign", local_key="campaign", platform_id="1",
        last_state={"State": "ON", "Status": "REJECTED"},
    )  # fmt: skip
    page = client.get(reverse("business_list") + "?sort=-requests").content.decode()
    assert 'aria-label="Требует внимания"' in page and "нет Метрики" in page
    assert "favicon.yandex.net/favicon/v2/nebo.salon" in page and 'aria-sort="descending"' in page


@pytest.mark.django_db
def test_campaign_list_pages_by_ten_only_when_more(client, owner):
    for i in range(10):
        Business.objects.create(user=owner, site_url=f"https://s{i}.ru/")
    assert 'class="pager"' not in client.get(reverse("business_list")).content.decode()
    Business.objects.create(user=owner, site_url="https://s10.ru/")
    page = client.get(reverse("business_list") + "?page=2").content.decode()
    assert 'class="pager"' in page and page.count("<tr>") == 1 + 1  # header + one row


@pytest.mark.django_db
def test_services_without_queries_are_named_with_what_to_do(client, with_params):
    Profile.objects.create(
        business=with_params, version=9, data={"services": [{"name": "Маникюр"}, {"name": "Кератин для бровей"}]}
    )
    page = client.get(reverse("business_params", args=[with_params.pk])).content.decode()
    assert "из описания без рекламы" in page and "Кератин для бровей" in page


@pytest.mark.django_db
def test_owner_edits_quick_links_on_own_site_only(client, written):
    business, _ = written
    url = reverse("business_params", args=[business.pk])
    rows = {"sitelinks-form": "1", "sitelink-title": ["Цены", ""], "sitelink-desc": ["", ""]}
    page = client.post(url, _params_post(business, **rows, **{"sitelink-url": ["https://evil.ru/x", ""]}))
    assert "должна вести на ваш сайт" in page.content.decode()
    client.post(url, _params_post(business, **rows, **{"sitelink-url": [f"{business.site_url}/ceny", ""]}))
    business.refresh_from_db()
    assert business.ad_settings["sitelinks"] == [
        {"title": "Цены", "description": "", "url": f"{business.site_url}/ceny"}
    ]


@pytest.mark.django_db
def test_site_check_is_queued_then_a_dead_page_blocks_create_until_it_leads_home(client, with_params):
    from django.utils import timezone

    with_params.stage = Business.Stage.PREVIEW
    with_params.ad_settings = {**with_params.ad_settings, "advertiser": {"kind": "legal", "inn": "1", "name": "ООО"}}
    with_params.save()
    from autotarget.campaigns.models import AdDraft

    with_params.clusters.update(is_selected=True, keywords=["маникюр"])
    for cluster in with_params.clusters.all():
        AdDraft.objects.create(cluster=cluster, titles=["Маникюр"], texts=["Запись онлайн"])
    pedicure = with_params.clusters.get(name="Педикюр")
    pedicure.landing_url = "https://nebo.salon/pedicure"
    pedicure.save()
    url = reverse("business_preview", args=[with_params.pk])
    assert "Открываем страницы" in client.get(url).content.decode()  # nothing checked yet: queued
    assert ProcrastinateJob.objects.filter(task_name__endswith="check_site").count() == 1
    ProcrastinateJob.objects.all().delete()

    finding = {"level": "block", "code": "page_down", "title": "Страница не открывается: ошибка 404", "fix": "",
               "services": ["Педикюр"], "url": "https://nebo.salon/pedicure", "by_llm": False}  # fmt: skip
    pages = [{"url": u} for u in ("https://nebo.salon/pedicure", with_params.site_url)]
    StepRun.objects.create(business=with_params, step="site_check", status=StepRun.Status.DONE,
                           finished_at=timezone.now(), result={"findings": [finding], "pages": pages})  # fmt: skip
    with_params.clusters.filter(name="Маникюр").update(landing_url=with_params.site_url)
    page = client.get(url).content.decode()
    assert "Мешает запуску" in page and "«Педикюр» — вести на главную" in page
    assert 'title="Сначала поправьте страницы' in page
    response = client.post(reverse("business_create", args=[with_params.pk]))
    assert response.url.endswith("#site-check") and with_params.plans.count() == 0

    client.post(reverse("business_site_check_home", args=[with_params.pk, pedicure.pk]))
    pedicure.refresh_from_db()
    assert pedicure.landing_url == with_params.site_url
    assert ProcrastinateJob.objects.filter(task_name__endswith="check_site").exists()
    page = client.get(url).content.decode()
    assert 'title="Сначала поправьте страницы' not in page and 'title="Проверяем сайт' in page  # waits for it


@pytest.mark.django_db
def test_site_check_pages_come_from_the_profile_before_ads_and_a_stuck_check_stops_waiting(business):
    from datetime import timedelta

    from django.utils import timezone
    from procrastinate.contrib.django.models import ProcrastinateEvent

    from autotarget.businesses import site_views, wizard
    from autotarget.businesses.tasks import landings, queue_site_check

    Profile.objects.create(business=business, version=1, data={"services": [
        {"name": "Маникюр", "source": "https://nebo.salon/nails"}, {"name": "Педикюр"}]})  # fmt: skip
    assert landings(business) == {"https://nebo.salon/nails": ["Маникюр"], business.site_url: ["Педикюр"]}

    assert queue_site_check(business) and site_views.waiting(business)
    job = ProcrastinateJob.objects.get(task_name__endswith="check_site")
    ProcrastinateEvent.objects.filter(job=job).update(at=timezone.now() - timedelta(minutes=3))
    assert not site_views.waiting(business)  # stuck: the buttons stop waiting for it

    business.ad_settings = {**business.ad_settings, "site_check": {"problems": 2}}
    assert wizard.steps(business, 1)[2].note == "Сайт: 2 проблемы"


@pytest.mark.django_db
def test_a_task_that_broke_between_steps_still_offers_retry(client, business):
    """No step recorded the failure (stand, 02.12.2026): the failed job alone shows it, not an endless clock."""
    from autotarget.semantics.tasks import queue_semantics

    business.stage = Business.Stage.SEMANTICS
    business.save()
    queue_semantics(business)
    url = reverse("business_detail", args=[business.pk])
    assert "Попробовать снова" not in client.get(url).content.decode()  # queued: still working
    ProcrastinateJob.objects.filter(task_name__endswith="semantics_business").update(status="failed")
    assert "Попробовать снова" in client.get(url).content.decode()
    client.post(reverse("business_retry", args=[business.pk]))
    assert ProcrastinateJob.objects.filter(task_name__endswith="semantics_business", status="todo").exists()
    assert "Попробовать снова" not in client.get(url).content.decode()  # the new job runs
