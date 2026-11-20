"""Records every pipeline step run (status, timing, result summary, cost) so the UI can show progress and errors."""

import hashlib
import json
import logging
from contextlib import contextmanager

from django.utils import timezone

from autotarget.accounts import services as accounts
from autotarget.businesses.models import Business, StepRun

log = logging.getLogger(__name__)


def inputs_hash(inputs: dict) -> str:
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, default=str).encode()).hexdigest()


@contextmanager
def step(business: Business, name: str, inputs: dict):
    """`with step(b, "collect", {...}) as run:` — marks the run done, or failed with a short error, and re-raises."""
    run = StepRun.objects.create(
        business=business,
        step=name,
        inputs_hash=inputs_hash(inputs),
        status=StepRun.Status.RUNNING,
        started_at=timezone.now(),
    )
    try:
        yield run
    except Exception as exc:
        log.exception("step %s failed for business %s", name, business.pk)
        accounts.mark_if_unauthorized(business.ad_account_id, exc)
        run.status, run.error = StepRun.Status.FAILED, str(exc)[:2000]
        raise
    else:
        run.status = StepRun.Status.DONE
    finally:
        run.finished_at = timezone.now()
        run.save()


def latest_runs(business: Business, names: list[str]) -> dict[str, StepRun | None]:
    runs = {name: None for name in names}
    for run in business.step_runs.filter(step__in=names).order_by("started_at"):
        runs[run.step] = run
    return runs
