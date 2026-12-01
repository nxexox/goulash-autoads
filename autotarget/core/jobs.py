"""Background jobs of one campaign run one at a time, on whichever worker is free.

Procrastinate's `lock`: no two jobs with the same lock run at once (a unique index over running jobs). Jobs of
different campaigns run in parallel; the hourly guard and an owner's «Запустить» never touch one campaign together.
"""

from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import AlreadyEnqueued


def campaign_lock(business_id: int) -> str:
    return f"campaign-{business_id}"


def pending(business_id: int, *tasks: str) -> bool:
    """A job of these tasks for this campaign is waiting or running."""
    from django.db.models import Q

    names = Q()
    for name in tasks:
        names |= Q(task_name__endswith=f".{name}")
    return ProcrastinateJob.objects.filter(names, status__in=("todo", "doing"), args__business_id=business_id).exists()


def defer(task, campaign: int, queueing_lock: str = "", /, **kwargs) -> bool:
    """Queue a job of the campaign; with `queueing_lock` — only if the same job is not waiting already."""
    if queueing_lock and ProcrastinateJob.objects.filter(queueing_lock=queueing_lock, status="todo").exists():
        return False
    try:
        task.configure(lock=campaign_lock(campaign), queueing_lock=queueing_lock or None).defer(**kwargs)
    except AlreadyEnqueued:  # queued between the check and here
        return False
    return True
