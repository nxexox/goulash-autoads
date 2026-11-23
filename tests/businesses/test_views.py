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
def test_anonymous_is_sent_to_login(client):
    assert client.get(reverse("business_list")).url.startswith(reverse("login"))


@pytest.mark.django_db
def test_new_business_normalizes_url_and_queues_research(client, owner):
    from autotarget.accounts.models import AdAccount

    account = AdAccount.objects.create(user=owner, login="owner", access_token="t")
    page = client.get(reverse("business_new")).content.decode()
    assert "В каком кабинете" not in page  # one account: no question
    response = client.post(reverse("business_new"), {"site_url": "salon.ru", "ad_account": account.pk})
    business = Business.objects.get()
    assert response.url == reverse("business_detail", args=[business.pk])
    assert business.site_url == "https://salon.ru" and business.user == owner and business.ad_account == account
    assert ProcrastinateJob.objects.filter(task_name__endswith="research_business").count() == 1


@pytest.mark.django_db
def test_several_accounts_owner_chooses_and_cannot_use_a_strangers(client, owner):
    from autotarget.accounts.models import AdAccount

    AdAccount.objects.create(user=owner, login="first", access_token="t")
    second = AdAccount.objects.create(user=owner, login="second", access_token="t")
    strangers = AdAccount.objects.create(user=User.objects.create(username="x"), login="x", access_token="t")
    assert "В каком кабинете" in client.get(reverse("business_new")).content.decode()
    client.post(reverse("business_new"), {"site_url": "a.ru", "ad_account": strangers.pk})
    assert not Business.objects.exists()
    client.post(reverse("business_new"), {"site_url": "a.ru", "ad_account": second.pk})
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
    assert client.get(url).content.decode().count('data-state="blank"') == 3  # nothing known yet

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
    url = reverse("business_preview", args=[with_params.pk])

    page = client.get(url).content.decode()
    assert "Проверка и запуск" in page and "Маникюр от 900 ₽" in page and "1 услугу" in page

    page = client.post(url, {f"ad-{draft.pk}-titles": ["Лучший маникюр"], f"ad-{draft.pk}-texts": ["Ок текст"]})
    assert "превосходная" in page.content.decode()

    client.post(
        url,
        {
            f"ad-{draft.pk}-titles": ["Маникюр от 700 ₽", ""],
            f"ad-{draft.pk}-texts": ["Запишитесь"],
            "callout": ["Парковка", ""],
            "photo": ["https://x/b.jpg"],
        },
    )
    draft.refresh_from_db()
    with_params.refresh_from_db()
    assert draft.titles == ["Маникюр от 700 ₽"] and draft.edited_by_user
    assert with_params.ad_settings["callouts"] == ["Парковка"]
    assert with_params.ad_settings["photos"] == [{"url": "https://x/b.jpg"}]


@pytest.mark.django_db
def test_tracking_page_offers_to_create_and_queues_setup(client, business):
    from autotarget.accounts.models import AdAccount

    business.ad_account = AdAccount.objects.create(user=business.user, login="o", access_token="t", metrika=[])
    business.save()
    page = client.get(reverse("business_tracking", args=[business.pk])).content.decode()
    assert "Создать счётчик и цели" in page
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
    assert list(ProcrastinateJob.objects.values_list("task_name", flat=True)) == [f"autotarget.{_module(task)}.{task}"]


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
    page = client.post(reverse("business_new"), {**form, "budget": "500"}).content.decode()
    assert "от 1500 ₽ в месяц" in page and not Business.objects.exists()

    client.post(reverse("business_new"), {**form, "budget": "40000"})
    business = Business.objects.get()
    assert business.mode == Business.Mode.AUTO
    assert business.brief == {"city": "Казань", "budget": "40000", "result": "call"}


@pytest.mark.django_db
def test_quick_preview_changes_budget_and_repicks_written_groups(client, with_params):
    from autotarget.campaigns.models import AdDraft

    for cluster in with_params.clusters.all():
        cluster.keywords = ["фраза"]
        cluster.save()
        AdDraft.objects.create(cluster=cluster, titles=["Заголовок"], texts=["Текст"])
    with_params.mode, with_params.stage = Business.Mode.AUTO, Business.Stage.PREVIEW
    with_params.brief = {"budget": "30000", "result": "form"}
    with_params.save()
    url = reverse("business_quick", args=[with_params.pk])

    assert "Где и сколько" in client.get(reverse("business_preview", args=[with_params.pk])).content.decode()
    client.post(url, {"region": "54", "budget": "100", "end": "2030-01-30", "result": "form"})
    with_params.refresh_from_db()
    assert with_params.ad_settings["budget"] == "30000"  # below the minimum: nothing changed

    client.post(url, {"region": "54", "budget": "1500", "end": "2030-01-30", "result": "visit"})
    with_params.refresh_from_db()
    assert with_params.ad_settings["budget"] == "1500" and with_params.ad_settings["goal"] is None
    assert with_params.brief["result"] == "visit"
    assert with_params.clusters.filter(is_selected=True).count() >= 1
