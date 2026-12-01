"""Simulation versions: run, change on the usual screens, run again, pick the best and move it to the campaign."""

from unittest import mock

import pytest
from django.urls import reverse

from autotarget.businesses.models import Business
from autotarget.campaigns.models import AdDraft
from autotarget.stats import versions
from autotarget.stats.models import SimRun

from .test_backtest import SETTINGS, business  # noqa: F401 — the fixture

pytestmark = pytest.mark.django_db
DEFER = "autotarget.stats.tasks.simulate_campaign.defer"


def _run(client, campaign, **post):
    with mock.patch(DEFER) as defer:
        client.post(reverse("business_simulate", args=[campaign.pk]), post)
    assert defer.called
    run = SimRun.objects.filter(source=versions.source_of(campaign)).first()
    SimRun.objects.filter(pk=run.pk).update(status="done")  # the worker's part is tested in test_backtest
    run.status = "done"
    return run


@pytest.fixture
def preview(business):  # noqa: F811
    business.stage = Business.Stage.PREVIEW
    business.save()
    forecast = {"service": "донаты", "phrases": 1, "shows": 900, "clicks": 60, "budget": "2000", "budget_max": "3000"}
    business.clusters.update(forecast=forecast)
    return business


def test_a_run_freezes_the_settings_it_ran_with(preview, client):
    client.force_login(preview.user)
    shown = client.get(reverse("business_list")).content.decode().count("Донаты")
    run = _run(client, preview)
    assert run.note == "Как в кампании" and run.base_id != preview.pk
    base = run.base
    assert base.ad_settings["sim_base"] and base.ad_settings["sim_source"] == preview.pk
    assert base.stage == Business.Stage.PREVIEW and base.clusters.count() == 1
    quick = _run(client, preview, budget="5000")
    assert quick.base.ad_settings["budget"] == "5000" and "бюджет 3 000 ₽ → 5 000 ₽" in quick.note
    page = client.get(reverse("business_list")).content.decode()
    assert page.count("Донаты") == shown  # versions are not campaigns


def test_edit_makes_a_draft_and_its_run_says_what_changed(preview, client):
    client.force_login(preview.user)
    shown = client.get(reverse("business_list")).content.decode().count("Донаты")
    first = _run(client, preview)
    response = client.post(reverse("sim_edit", args=[first.pk]))
    draft = Business.objects.get(pk=int(response.url.strip("/").split("/")[1]))
    assert versions.is_draft(draft) and draft.ad_settings["sim_parent"] == first.pk
    page = client.get(reverse("business_preview", args=[draft.pk])).content.decode()
    assert "Новая версия для симуляции" in page and 'id="create-form"' not in page and 'form="sim-form"' in page
    client.post(reverse("business_create", args=[draft.pk]))
    draft.refresh_from_db()
    assert draft.stage == Business.Stage.PREVIEW  # a version never goes to Direct by itself
    draft.ad_settings = {**draft.ad_settings, "budget": "6000"}
    draft.save()
    AdDraft.objects.filter(cluster__business=draft).update(titles=["Донаты за минуту"])
    second = _run(client, draft)
    assert second.base_id == draft.pk and "бюджет 3 000 ₽ → 6 000 ₽" in second.note and "объявления: 1" in second.note
    draft.refresh_from_db()
    assert not versions.is_draft(draft) and draft.ad_settings["sim_base"]
    page = client.get(reverse("business_list")).content.decode()
    assert page.count("Донаты") == shown


def test_apply_before_direct_moves_settings_services_and_texts(preview, client):
    client.force_login(preview.user)
    run = _run(client, preview)
    run.base.ad_settings = {**run.base.ad_settings, "budget": "7000"}
    run.base.save()
    AdDraft.objects.filter(cluster__business=run.base).update(titles=["Новый заголовок"])
    client.post(reverse("sim_apply", args=[run.pk]))
    preview.refresh_from_db()
    assert preview.ad_settings["budget"] == "7000" and not preview.ad_settings.get("simulated")
    assert AdDraft.objects.get(cluster__business=preview).titles == ["Новый заголовок"]
    assert preview.stage == Business.Stage.PREVIEW  # nothing created, nothing launched


def test_apply_to_a_live_campaign_goes_through_the_usual_change(business, client):  # noqa: F811
    client.force_login(business.user)
    run = _run(client, business)
    run.base.ad_settings = {**run.base.ad_settings, "budget": "9000", "photos": ["x"]}
    run.base.save()
    with mock.patch("autotarget.campaigns.tasks.queue_action") as queue:
        client.post(reverse("sim_apply", args=[run.pk]))
    (_, action), params = queue.call_args
    assert action == "settings" and params["new"]["budget"] == "9000" and params["new"]["photos"] == []


def test_best_is_most_requests_then_cheaper(preview):
    def run(conv, cpa):
        return SimRun(pk=conv * 100 + cpa, status="done", result={"range": {"conversions": conv, "cpa": cpa}})

    runs = [run([4, 6], [900, 1100]), run([5, 7], [1000, 1200]), run([5, 7], [800, 1000])]
    assert versions.best(runs) == runs[2].pk
    assert versions.best([SimRun(status="running", result={})]) is None


def test_only_ten_versions_stay(preview, client):
    client.force_login(preview.user)
    for _ in range(12):  # no daily limit: a simulation costs nothing
        _run(client, preview)
    assert SimRun.objects.filter(source=preview).count() == versions.KEEP_VERSIONS
    bases = Business.objects.filter(ad_settings__contains={"sim_base": True})
    assert bases.count() == versions.KEEP_VERSIONS and Business.objects.filter(pk=preview.pk).exists()


def test_settings_change_with_a_new_budget_sets_it_in_direct(business):  # noqa: F811
    from autotarget.campaigns import tasks

    executor = mock.Mock()
    new = {**business.ad_settings, "budget": "9000", "end": "2026-12-25"}
    with mock.patch.object(tasks, "executor_for", return_value=executor), mock.patch.object(tasks, "sync_status"):
        tasks.campaign_action(business.pk, "settings", {"new": new, "negatives": []})
    executor.set_budget.assert_called_once_with("9000", "2026-11-20", "2026-12-25", before="3000")
    business.refresh_from_db()
    assert business.ad_settings["budget"] == "9000" and business.ad_settings["start"] == "2026-11-20"
