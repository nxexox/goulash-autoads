from django.utils import timezone
from procrastinate.contrib.django import app

from .models import ApiCache


@app.periodic(cron="30 3 * * *")
@app.task(queue="maintenance")
def purge_api_cache(timestamp: int) -> int:
    deleted, _ = ApiCache.objects.filter(expires_at__lt=timezone.now()).delete()
    return deleted


@app.periodic(cron="* * * * *")
@app.task(queue="maintenance", queueing_lock="stalled")
async def retry_stalled(timestamp: int) -> int:
    """A job whose worker died (a restart, a deploy, an OOM) stays «doing» forever and its screen hangs. Workers send
    a heartbeat; a job without one for 2 minutes is put back in the queue. Our tasks are safe to repeat: the
    pipeline steps start over, the executor checks what Direct already has."""
    stalled = list(await app.job_manager.get_stalled_jobs(seconds_since_heartbeat=120))
    retried = 0
    for job in stalled:
        try:  # a job can finish between the listing and the retry: skip it, the others still go back
            await app.job_manager.retry_job_by_id_async(job.id, retry_at=timezone.now())
            retried += 1
        except Exception:  # noqa: BLE001
            continue
    return retried
