"""The side runs of an owner's simulation (the range, the run without the optimiser) in their own processes: the
simulator is pure Python, one core per run. Kept apart from `tasks`: a spawned process imports this module before
Django is set up, so nothing here touches models at import time."""

_progress = None  # the queue to the task that waits for the runs


def init(progress) -> None:
    global _progress
    import django

    django.setup()  # DJANGO_SETTINGS_MODULE comes from the parent's environment
    _progress = progress


def run(job):
    """One run on a throwaway copy, rolled back at the end. `job` — (slot, business id, seed, options, first day)."""
    from autotarget.businesses.models import Business
    from autotarget.stats import backtest
    from autotarget.stats.tasks import _cabinet_scenario

    n, source_pk, seed, opts, start = job
    report = None if _progress is None else (lambda share: _progress.put((n, share)))
    scenario = _cabinet_scenario(Business.objects.get(pk=source_pk), seed)
    return backtest.run(source_pk, scenario, opts, isolate=True, start_day=start, on_progress=report)
