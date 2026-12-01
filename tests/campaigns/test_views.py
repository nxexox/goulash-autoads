import pytest
from django.urls import reverse
from procrastinate.contrib.django.models import ProcrastinateJob

from autotarget.businesses.models import Business
from autotarget.campaigns.models import Plan, PlatformObject
from tests.businesses.test_views import business, owner, with_params  # noqa: F401 — fixtures

pytestmark = pytest.mark.django_db


def test_create_freezes_plan_and_queues_executor(client, with_params):  # noqa: F811
    with_params.stage = Business.Stage.PREVIEW
    with_params.ad_settings = {**with_params.ad_settings, "advertiser": {"kind": "ip", "inn": "1", "name": "ИП"}}
    with_params.save()
    response = client.post(reverse("business_create", args=[with_params.pk]))
    assert response.url == reverse("business_detail", args=[with_params.pk])
    with_params.refresh_from_db()
    assert with_params.stage == Business.Stage.CREATING
    plan = Plan.objects.get()
    assert plan.version == 1 and plan.snapshot["campaign"]["budget"] == "30000" and "Покажем" in plan.summary
    assert ProcrastinateJob.objects.filter(task_name__endswith="create_campaign").exists()


def test_campaign_screen_and_actions(client, with_params):  # noqa: F811
    with_params.stage = Business.Stage.CREATED
    with_params.save()
    PlatformObject.objects.create(
        business=with_params,
        kind="campaign",
        local_key="campaign",
        platform_id="716",
        last_state={"Status": "DRAFT", "State": "OFF"},
    )
    page = client.get(reverse("business_campaign", args=[with_params.pk])).content.decode()
    assert "кампания № 716" in page and "Запустить рекламу" in page and "Черновик" in page

    client.post(reverse("business_action", args=[with_params.pk, "launch"]))  # the page queued a site check
    assert not ProcrastinateJob.objects.filter(task_name__endswith="campaign_action").exists()  # «Запустить» waits
    ProcrastinateJob.objects.filter(task_name__endswith="check_site").delete()
    client.post(reverse("business_action", args=[with_params.pk, "launch"]))
    assert ProcrastinateJob.objects.filter(task_name__endswith="campaign_action", args__action="launch").exists()


def test_budget_below_direct_minimum_is_refused(client, with_params):  # noqa: F811
    with_params.stage = Business.Stage.LAUNCHED
    with_params.save()
    client.post(reverse("business_action", args=[with_params.pk, "budget"]), {"budget": "100", "end": "2030-01-30"})
    assert not ProcrastinateJob.objects.filter(task_name__endswith="campaign_action").exists()


def test_campaign_screen_is_closed_before_creation(client, with_params):  # noqa: F811
    assert client.get(reverse("business_campaign", args=[with_params.pk])).status_code == 404


def test_guard_pause_is_explained_on_the_status(client, with_params):  # noqa: F811
    from autotarget.campaigns.journal import log_change

    with_params.stage = Business.Stage.LAUNCHED
    with_params.save()
    PlatformObject.objects.create(
        business=with_params,
        kind="campaign",
        local_key="campaign",
        platform_id="716",
        last_state={"Status": "ACCEPTED", "State": "SUSPENDED"},
    )
    log_change(
        with_params, "pause", reason_code="budget_guard", actor="system", reason_params={"spent": "280", "limit": "300"}
    )
    page = client.get(reverse("business_campaign", args=[with_params.pk])).content.decode()
    assert "потрачено 280 ₽ из 300 ₽" in page and "увеличьте бюджет" in page


@pytest.fixture
def created(with_params):  # noqa: F811
    from autotarget.campaigns.models import AdDraft

    with_params.stage = Business.Stage.LAUNCHED
    with_params.save()
    nails = with_params.clusters.get(name="Маникюр")
    AdDraft.objects.create(cluster=nails, titles=["Маникюр от 900 ₽"], texts=["Запишитесь онлайн"])
    PlatformObject.objects.create(
        business=with_params,
        kind="campaign",
        local_key="campaign",
        platform_id="716",
        last_state={"Status": "ACCEPTED", "State": "ON"},
    )
    PlatformObject.objects.create(business=with_params, kind="ad", local_key=f"group-{nails.pk}:ad", platform_id="9001")
    return with_params


def test_campaign_overview_summarizes_and_each_block_has_its_page(client, created):
    page = client.get(reverse("business_campaign", args=[created.pk])).content.decode()
    assert "Маникюр от 900 ₽" in page and reverse("business_ads", args=[created.pk]) in page
    assert (
        reverse("business_settings", args=[created.pk]) in page
        and reverse("business_journal", args=[created.pk]) in page
    )
    assert 'name="ad-' not in page  # editing lives on its own page
    ads = client.get(reverse("business_ads", args=[created.pk])).content.decode()
    assert 'name="ad-' in ads and "data-confirm" in ads
    settings = client.get(reverse("business_settings", args=[created.pk])).content.decode()
    assert "плитки" in settings and "Вернуть как советовали" in settings and "data-confirm" in settings


def test_journal_filters_by_who_and_text(client, created):
    from autotarget.campaigns.models import ChangeLog

    ChangeLog.objects.create(
        business=created, action="pause", reason_code="owner_paused", actor="user", before={}, after={}
    )
    ChangeLog.objects.create(
        business=created,
        action="pause",
        reason_code="budget_guard",
        actor="system",
        before={},
        after={},
        reason_params={"spent": "290", "limit": "300"},
    )
    url = reverse("business_journal", args=[created.pk])
    assert client.get(url, {"who": "user"}).content.decode().count('class="ic"') == 1
    assert "Ничего не нашли" in client.get(url, {"q": "нет такого текста"}).content.decode()


def test_action_result_shows_queue_then_what_direct_accepted(client, created):
    client.post(reverse("business_action", args=[created.pk, "pause"]))
    status = client.get(reverse("business_action_status", args=[created.pk])).content.decode()
    assert "Отправляем в Директ: пауза" in status


def test_save_settings_queues_worker_with_new_settings(client, created):
    client.post(
        reverse("business_save_settings", args=[created.pk]),
        {
            "region": "54",
            "network": "on",
            "schedule": "hours",
            "hour_from": "10",
            "hour_to": "20",
            "negatives": "плитки\nбесплатно",
        },
    )
    job = ProcrastinateJob.objects.get(task_name__endswith="campaign_action")
    assert job.args["action"] == "settings"
    assert job.args["params"]["new"]["schedule"] == {"mode": "hours", "from": 10, "to": 20}
    assert job.args["params"]["new"]["budget"] == "30000"  # untouched by this form
    assert job.args["params"]["negatives"] == ["плитки", "бесплатно"]


def test_save_ads_checks_rules_and_queues_only_changes(client, created):
    url = reverse("business_save_ads", args=[created.pk])
    client.post(url, {"ad-9001-titles": ["Лучший маникюр"], "ad-9001-texts": ["Запишитесь онлайн"]})
    assert not ProcrastinateJob.objects.exists()
    client.post(url, {"ad-9001-titles": ["Маникюр от 900 ₽"], "ad-9001-texts": ["Запишитесь онлайн"]})
    assert not ProcrastinateJob.objects.exists()  # nothing changed
    client.post(url, {"ad-9001-titles": ["Маникюр от 900 ₽", "Маникюр у метро"], "ad-9001-texts": ["Запишитесь"]})
    job = ProcrastinateJob.objects.get()
    assert job.args["params"]["ads"] == {
        "9001": {"titles": ["Маникюр от 900 ₽", "Маникюр у метро"], "texts": ["Запишитесь"]}
    }


def test_rejected_ad_is_explained_and_texts_open(client, created):
    PlatformObject.objects.filter(kind="ad").update(
        last_state={"Status": "REJECTED", "StatusClarification": "Сайт недоступен для проверки"}
    )
    page = client.get(reverse("business_ads", args=[created.pk])).content.decode()
    assert "Яндекс отклонил объявление «Маникюр»" in page and "Проверьте, что сайт открывается" in page
    assert "<details open>" in page


def test_ended_period_offers_renewal_from_today(client, created):
    from datetime import date

    created.ad_settings = {**created.ad_settings, "start": "2020-01-01", "end": "2020-01-30"}
    created.save()
    page = client.get(reverse("business_campaign", args=[created.pk])).content.decode()
    assert "Срок рекламы закончился 30.01.2020" in page and "Продлить рекламу" in page

    end = date.fromordinal(date.today().toordinal() + 9).isoformat()
    client.post(reverse("business_action", args=[created.pk, "budget"]), {"budget": "1000", "end": end})
    job = ProcrastinateJob.objects.get(task_name__endswith="campaign_action")
    assert job.args["params"] == {"budget": "1000", "end": end, "start": date.today().isoformat()}


def test_settings_show_negative_words_grouped_by_reason(client, created):
    from autotarget.semantics.models import NegativeKeyword

    NegativeKeyword.objects.create(
        business=created, phrase="порно", source="llm", category="adult", reason="маникюр порно"
    )
    NegativeKeyword.objects.create(business=created, phrase="мое", source="user")
    page = client.get(reverse("business_settings", args=[created.pk])).content.decode()
    assert "Взрослый контент" in page and 'data-neg="порно"' in page and "Отсекает запросы: маникюр порно" in page
    assert "Добавлены вами" in page and 'name="negatives"' in page
