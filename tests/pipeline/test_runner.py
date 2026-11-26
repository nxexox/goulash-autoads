import pytest

from autotarget.accounts.models import User
from autotarget.businesses.models import Business, StepRun
from autotarget.pipeline.runner import inputs_hash, latest_runs, step

pytestmark = pytest.mark.django_db


@pytest.fixture
def business():
    return Business.objects.create(user=User.objects.create(username="o"), site_url="https://x.ru")


def test_successful_step_is_recorded(business):
    with step(business, "collect", {"url": "https://x.ru"}) as run:
        run.result = {"pages": 3}
    run.refresh_from_db()
    assert run.status == StepRun.Status.DONE and run.result == {"pages": 3} and run.finished_at


def test_failed_step_keeps_error_and_reraises(business):
    with pytest.raises(RuntimeError), step(business, "collect", {}):
        raise RuntimeError("site is down")
    run = StepRun.objects.get()
    assert run.status == StepRun.Status.FAILED and "site is down" in run.error


def test_latest_runs_returns_last_run_per_step(business):
    with pytest.raises(RuntimeError), step(business, "collect", {}):
        raise RuntimeError
    with step(business, "collect", {}):
        pass
    runs = latest_runs(business, ["collect", "profile"])
    assert runs["collect"].status == StepRun.Status.DONE and runs["profile"] is None


def test_inputs_hash_is_order_independent():
    assert inputs_hash({"a": 1, "b": 2}) == inputs_hash({"b": 2, "a": 1})


@pytest.mark.django_db
def test_progress_uses_typical_duration_and_never_claims_done():
    from datetime import timedelta

    from django.utils import timezone

    from autotarget.accounts.models import User
    from autotarget.businesses.models import Business, StepRun
    from autotarget.pipeline.runner import progress

    business = Business.objects.create(user=User.objects.create(username="p"), site_url="https://x.ru/")
    now = timezone.now()
    for took in (30, 40, 50):  # typical = 40 s
        StepRun.objects.create(
            business=business,
            step="collect",
            inputs_hash="h",
            status="done",
            started_at=now - timedelta(seconds=took),
            finished_at=now,
        )
    running = StepRun.objects.create(
        business=business, step="collect", inputs_hash="h", status="running", started_at=now - timedelta(seconds=20)
    )
    assert progress(running, now) == 50
    assert progress(running, now + timedelta(minutes=5)) == 95  # slower than usual: wait at 95%
    assert progress(None, now) == 0


def test_temporary_api_error_tells_the_owner_to_try_later(db):
    from autotarget.accounts.models import User
    from autotarget.businesses.models import Business
    from autotarget.core.http import ApiError
    from autotarget.pipeline import runner

    business = Business.objects.create(user=User.objects.create(username="t"), site_url="https://x.ru/")
    try:
        with runner.step(business, "create", {}):
            raise ApiError("direct", "adextensions.add: Сервис временно недоступен", code=1000, retryable=True)
    except ApiError:
        pass
    run = business.step_runs.get(step="create")
    assert run.status == "failed" and run.error == runner.TEMPORARY
