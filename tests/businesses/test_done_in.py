from datetime import timedelta

import pytest
from django.utils import timezone

from autotarget.accounts.models import User
from autotarget.businesses.models import Business, StepRun
from autotarget.businesses.views import _done_in

pytestmark = pytest.mark.django_db


def _run(business, step, start, seconds):
    return StepRun.objects.create(
        business=business,
        step=step,
        inputs_hash="x",
        status=StepRun.Status.DONE,
        started_at=start,
        finished_at=start + timedelta(seconds=seconds),
    )


def test_counts_the_last_unbroken_round_and_only_when_fresh():
    business = Business.objects.create(user=User.objects.create(username="o"), site_url="https://x.ru/")
    now = timezone.now()
    _run(business, "seeds", now - timedelta(hours=1), 30)  # the owner paused an hour before the ads
    _run(business, "ads", now - timedelta(seconds=100), 60)
    _run(business, "photos", now - timedelta(seconds=35), 20)
    text = _done_in(business, ["seeds", "ads", "photos"])
    assert "1 мин 25 с" in text  # from the ads start to the photos end, not from an hour ago
    StepRun.objects.update(finished_at=now - timedelta(hours=1))
    assert _done_in(business, ["seeds", "ads", "photos"]) == ""  # an old round: no banner
