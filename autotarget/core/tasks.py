from django.utils import timezone
from procrastinate.contrib.django import app

from .models import ApiCache


@app.periodic(cron="30 3 * * *")
@app.task(queue="maintenance")
def purge_api_cache(timestamp: int) -> int:
    deleted, _ = ApiCache.objects.filter(expires_at__lt=timezone.now()).delete()
    return deleted
