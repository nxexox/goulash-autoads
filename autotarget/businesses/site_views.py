"""«Сайт и заявки» block: shown on «Проверка и запуск» and on the campaign page; the check itself runs in a task."""

from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from procrastinate.contrib.django.models import ProcrastinateEvent, ProcrastinateJob

from autotarget.pipeline.runner import latest_runs

from .models import Business, StepRun
from .tasks import SITE_CHECK, landings, queue_site_check

LEVELS = [
    ("block", "Мешает запуску"),
    ("tracking", "Мешает считать заявки"),
    ("advice", "Может снижать число заявок"),
    ("unknown", "Не удалось проверить"),
]


CHECK_WAIT = timedelta(minutes=2)  # «Создать» and «Запустить» wait for a check no longer than this


def waiting(business: Business) -> bool:
    """A check is on its way and not stuck: the buttons that send the campaign to Direct wait for it."""
    job = (
        ProcrastinateJob.objects.filter(queueing_lock=f"site-check-{business.pk}", status__in=("todo", "doing"))
        .order_by("-id")
        .first()
    )
    if job is None:
        return False
    queued = ProcrastinateEvent.objects.filter(job=job, type="deferred").values_list("at", flat=True).first()
    return queued is not None and timezone.now() - queued < CHECK_WAIT


def _queued(business: Business) -> bool:
    return ProcrastinateJob.objects.filter(
        queueing_lock=f"site-check-{business.pk}", status__in=("todo", "doing")
    ).exists()


def blocked_services(business: Business) -> list[str]:
    """Services whose ad page did not open at the last check, still in the ad with the same page."""
    run = latest_runs(business, [SITE_CHECK])[SITE_CHECK]
    if run is None or run.status != StepRun.Status.DONE:
        return []
    page_of = {s: url for url, services in landings(business).items() for s in services}
    down = {(s, f["url"]) for f in run.result.get("findings", []) if f["level"] == "block" for s in f["services"]}
    return sorted(s for s, url in down if page_of.get(s) == url)


def context(business: Business, *, start: bool = True) -> dict:
    """The last check grouped by level; a check is queued when there is none yet or the ad pages changed."""
    run = latest_runs(business, [SITE_CHECK])[SITE_CHECK]
    busy = _queued(business) or bool(run and run.status == StepRun.Status.RUNNING)
    checked = {p["url"] for p in run.result.get("pages", [])} if run and run.status == StepRun.Status.DONE else set()
    if (
        start
        and not busy
        and (run is None or (run.status == StepRun.Status.DONE and checked != set(landings(business))))
    ):
        busy = queue_site_check(business) or _queued(business)
    done = run if run and run.status == StepRun.Status.DONE else None
    clusters = {c.name: c.pk for c in business.clusters.filter(is_selected=True)}
    findings = [
        {**f, "home": [(s, clusters[s]) for s in f["services"] if s in clusters] if f["level"] == "block" else []}
        for f in (done.result.get("findings", []) if done else [])
    ]
    groups = [(level, title, [f for f in findings if f["level"] == level]) for level, title in LEVELS]
    blocked = blocked_services(business)
    wait = waiting(business)
    return {
        "check_gate": "blocked" if blocked else "wait" if wait else "",
        "check_waiting": wait,
        "check": done,
        "check_failed": run if run and run.status == StepRun.Status.FAILED else None,
        "check_busy": busy,
        "check_groups": [g for g in groups if g[2]],
        "check_pages": done.result.get("pages", []) if done else [],
        "check_blocked": blocked,
    }


@login_required
def site_check(request, pk: int):
    """GET — the block (HTMX polls it while the check runs); POST — check again."""
    business = get_object_or_404(Business, pk=pk, user=request.user)
    if request.method == "POST":
        queue_site_check(business)
    return render(request, "businesses/_site_check.html", {"business": business, **context(business)})


@login_required
@require_POST
def site_check_home(request, pk: int, cluster_id: int):
    """«Вести на главную»: the service's ads lead to the home page instead of a page that does not open."""
    business = get_object_or_404(Business, pk=pk, user=request.user)
    if business.stage == Business.Stage.PREVIEW:
        business.clusters.filter(pk=cluster_id).update(landing_url=business.site_url)
        queue_site_check(business)
    return redirect(reverse("business_preview", args=[pk]) + "#site-check")
