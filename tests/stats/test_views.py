from datetime import date
from decimal import Decimal

import pytest
from django.core.management import call_command
from django.urls import reverse

from autotarget.businesses.models import Business
from autotarget.stats.models import StatsDaily
from tests.businesses.test_views import business, owner, with_params  # noqa: F401 — fixtures

pytestmark = pytest.mark.django_db


def test_results_show_totals_cost_per_request_and_clients(client, with_params):  # noqa: F811
    with_params.stage = Business.Stage.LAUNCHED
    with_params.ad_settings = {**with_params.ad_settings, "goal": {"counter_id": 1, "goal_id": 7, "name": "Форма"}}
    with_params.save()
    StatsDaily.objects.create(
        business=with_params,
        date=date(2030, 1, 2),
        campaign_id=1,
        impressions=100,
        clicks=10,
        cost=Decimal("300"),
        conversions={"7": 3},
    )
    client.post(reverse("business_add_sale", args=[with_params.pk]), {"date": "2030-01-03", "amount": "2500"})

    page = client.get(reverse("business_results", args=[with_params.pk])).content.decode()
    assert "300 ₽" in page and "по 30 ₽" in page  # cost per click
    assert "100 ₽" in page  # cost per request: 300 / 3
    assert ">1</b><span>клиентов на 2" in page  # 2 500 ₽ of sales
    assert ">300 ₽</b><span>цена клиента" in page


def test_demo_command_fills_marked_data(client, with_params):  # noqa: F811
    with_params.stage = Business.Stage.LAUNCHED
    with_params.save()
    call_command("demo_stats", with_params.pk, days=5)
    with_params.refresh_from_db()
    assert with_params.is_demo and with_params.stats.count() == 5
    assert "демонстрационные данные" in client.get(reverse("business_results", args=[with_params.pk])).content.decode()
