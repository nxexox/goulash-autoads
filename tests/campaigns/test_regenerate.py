import pytest
from django.urls import reverse

from autotarget.accounts.models import AdAccount, User
from autotarget.businesses.models import Business, Profile
from autotarget.campaigns import regenerate
from autotarget.campaigns.models import AdDraft, Regeneration
from autotarget.pipeline.ads import AdResult
from autotarget.semantics.models import Cluster

pytestmark = pytest.mark.django_db


@pytest.fixture
def business():
    user = User.objects.create(username="o")
    account = AdAccount.objects.create(user=user, login="o", access_token="t")
    b = Business.objects.create(user=user, ad_account=account, site_url="https://nebo.salon/", stage="preview")
    Profile.objects.create(business=b, version=1, data={"services": [{"name": "маникюр", "price": "от 900 ₽"}]})
    return b


def test_the_limit_is_per_account_in_a_rolling_day(settings, business):
    settings.REGENERATIONS_PER_DAY = 2
    other = Business.objects.create(user=business.user, ad_account=business.ad_account, site_url="https://x.ru/")
    assert regenerate.start(business, "ad") and regenerate.start(other, "ad")
    assert regenerate.left(business) == 0 and regenerate.start(business, "ad") is None
    Regeneration.objects.update(created_at="2000-01-01T00:00:00Z")  # a day later the window is free again
    assert regenerate.left(business) == 2


def test_rewrite_runs_in_the_background_and_greys_out_its_block(client, monkeypatch, business):
    from procrastinate.contrib.django.models import ProcrastinateJob

    from autotarget.campaigns import tasks

    client.force_login(business.user)
    draft = AdDraft.objects.create(cluster=Cluster.objects.create(business=business, name="маникюр"), titles=["Старое"])
    response = client.post(reverse("business_rewrite", args=[business.pk, "ad"]), {"draft": draft.pk})
    assert response.url.endswith(f"#ad-{draft.pk}") and ProcrastinateJob.objects.filter(task_name__endswith="rewrite")
    assert regenerate.running(business) == {f"ad:{draft.pk}"}
    status = reverse("business_rewrite_status", args=[business.pk])
    assert client.get(status).status_code == 204  # still running: the screen waits
    second = client.post(reverse("business_rewrite", args=[business.pk, "ad"]), {"draft": draft.pk})
    assert second.status_code == 302 and Regeneration.objects.count() == 1  # the same block is not queued twice

    monkeypatch.setattr(
        regenerate.ad_mix, "write_ad", lambda *a, **k: AdResult(["Маникюр от 900 ₽"], ["Запишитесь онлайн"], 5)
    )
    monkeypatch.setattr(regenerate.clients, "llm_client", lambda *_a: None)
    tasks.rewrite(regeneration_id=Regeneration.objects.get().pk)
    draft.refresh_from_db()
    assert draft.titles == ["Маникюр от 900 ₽"] and not regenerate.running(business)
    assert client.get(status)["HX-Refresh"] == "true"
    from autotarget.campaigns.models import AdDraftVersion

    versions = AdDraftVersion.objects.filter(business=business).order_by("pk")
    assert [(v.source, v.titles) for v in versions] == [  # the old copy is kept as the baseline, the rewrite appended
        ("generated", ["Старое"]),
        ("rewrite", ["Маникюр от 900 ₽"]),
    ]


def test_delete_a_draft_campaign_removes_it_at_once(client, business):
    client.force_login(business.user)
    client.post(reverse("business_delete", args=[business.pk]))
    assert not Business.objects.exists()


def test_delete_a_created_campaign_goes_through_direct(monkeypatch, business):
    from autotarget.campaigns import tasks
    from autotarget.engine.executor import Executor

    business.platform_objects.create(kind="campaign", local_key="campaign", platform_id="77")
    monkeypatch.setattr(Executor, "remove", lambda self: "archived")
    monkeypatch.setattr(tasks, "executor_for", lambda b: Executor(b, None))
    tasks.delete_business(business_id=business.pk)
    assert not Business.objects.exists()


@pytest.mark.parametrize(
    "delete_errors,expected,calls",
    [([], "deleted", ["delete"]), ([{"Code": 8300}], "archived", ["delete", "suspend", "archive"])],
)
def test_remove_deletes_a_campaign_that_never_ran_else_stops_and_archives(business, delete_errors, expected, calls):
    from autotarget.engine.executor import Executor
    from autotarget.integrations.direct.client import DirectResponse

    seen = []

    class Direct:
        def call(self, service, method, params, version="v5"):
            seen.append(method)
            key = f"{method.capitalize()}Results"
            return DirectResponse({key: [{"Errors": delete_errors} if method == "delete" else {}]}, None, None)

    business.platform_objects.create(kind="campaign", local_key="campaign", platform_id="77")
    assert Executor(business, Direct()).remove() == expected and seen == calls


def test_balance_is_read_from_the_shared_account_and_tells_how_long_it_lasts(monkeypatch, business):
    from decimal import Decimal

    from autotarget import clients
    from autotarget.accounts import services
    from autotarget.campaigns.views import money_days

    class Live4:
        def call(self, method, param=None, safe=False):
            assert method == "AccountManagement"
            return {"Accounts": [{"Amount": "815.07"}]}

    monkeypatch.setattr(clients, "live4_client", lambda token: Live4())
    services.refresh_balance(business.ad_account)
    assert business.ad_account.balance == Decimal("815.07")
    business.ad_settings = {"budget": "3000", "start": "2026-12-01", "end": "2026-12-30"}  # 100 ₽ a day
    assert money_days(business) == 8


def test_draw_pictures_by_button_adds_them_to_the_library(client, monkeypatch, settings, tmp_path, business):
    from autotarget.campaigns import tasks
    from tests.campaigns.test_tasks import FakeLlm

    settings.MEDIA_ROOT = tmp_path
    monkeypatch.setattr(regenerate.clients, "llm_client", lambda *_a, **_k: FakeLlm())
    business.ad_settings = {"photos": [{"url": "https://nebo.salon/a.jpg", "source": "site", "groups": []}]}
    business.save()
    cluster = Cluster.objects.create(business=business, name="маникюр")
    client.force_login(business.user)
    response = client.post(reverse("business_rewrite", args=[business.pk, "images"]), {"group": cluster.pk})
    assert response.url.endswith("#photos") and regenerate.running(business) == {f"images:{cluster.pk}"}

    tasks.rewrite(regeneration_id=Regeneration.objects.get().pk)
    business.refresh_from_db()
    drawn = [p for p in business.ad_settings["photos"] if p["source"] == "generated"]
    assert len(drawn) == 1 and all(p["groups"] == ["маникюр"] and p["prompt"] for p in drawn)
    assert business.ad_settings["photos"][-1]["source"] == "site"  # the old library stays, new pictures first
    assert business.ad_settings["images_drawn"] == ["маникюр"] and not regenerate.running(business)


def test_a_long_failure_still_releases_the_block(monkeypatch, business):
    from autotarget.campaigns import tasks

    cluster = Cluster.objects.create(business=business, name="маникюр")
    regen = Regeneration.objects.create(
        business=business, kind="images", target=f"images:{cluster.pk}", status="running", note="ж" * 150
    )

    def boom(*a):
        raise RuntimeError("пожелание не подходит для рекламы: " + "причина " * 100)

    monkeypatch.setattr(regenerate, "redraw", boom)
    tasks.rewrite(regeneration_id=regen.pk)
    regen.refresh_from_db()
    assert regen.status == "failed" and regen.error.startswith("пожелание") and not regenerate.running(business)
