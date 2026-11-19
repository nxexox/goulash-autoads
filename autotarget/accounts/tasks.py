from dataclasses import asdict

from django.utils import timezone
from procrastinate.contrib.django import app

from autotarget import clients

from . import services
from .models import AdAccount


@app.task(queue="sync", retry=3)
def sync_metrika(ad_account_id: int) -> int:
    """Store the account's Metrika counters with their goals; the wizard offers them as campaign goals."""
    account = AdAccount.objects.get(pk=ad_account_id)
    metrika = clients.metrika_client(services.access_token(account, clients.oauth_client()))
    account.metrika = [{**asdict(c), "goals": [asdict(g) for g in metrika.goals(c.id)]} for c in metrika.counters()]
    account.metrika_synced_at = timezone.now()
    account.save(update_fields=["metrika", "metrika_synced_at"])
    return len(account.metrika)
