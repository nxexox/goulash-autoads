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


# a busy or briefly unavailable API (Direct's 52/506/1000, 5xx): nothing to fix, only to wait; no automatic retry
TEMPORARY = (
    "Яндекс временно не ответил. Попробуйте ещё раз через несколько минут — "
    "то, что уже успели сделать, повторно не создастся."
)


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
        run.status, run.error = (
            StepRun.Status.FAILED,
            (TEMPORARY if getattr(exc, "retryable", False) else str(exc))[:2000],
        )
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


DEFAULT_STEP_SECONDS = 60
HISTORY = 20


def typical_seconds(step_name: str) -> float:
    """How long the step usually takes: median of its recent successful runs (any business), for progress bars."""
    runs = StepRun.objects.filter(
        step=step_name, status=StepRun.Status.DONE, started_at__isnull=False, finished_at__isnull=False
    ).order_by("-finished_at")[:HISTORY]
    took = sorted((r.finished_at - r.started_at).total_seconds() for r in runs)
    return max(took[len(took) // 2], 1.0) if took else DEFAULT_STEP_SECONDS


def progress(run: StepRun | None, now) -> int:
    """0–100 for one step; a running step creeps towards 95% by its typical duration and never claims done."""
    if run is None:
        return 0
    if run.status == StepRun.Status.DONE:
        return 100
    if run.status != StepRun.Status.RUNNING or not run.started_at:
        return 0
    return min(95, int((now - run.started_at).total_seconds() * 100 / typical_seconds(run.step)))
