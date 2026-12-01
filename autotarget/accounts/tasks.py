from dataclasses import asdict

from django.utils import timezone
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.businesses import ad_settings
from autotarget.businesses.models import Business
from autotarget.pipeline import tracking
from autotarget.pipeline.runner import step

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


@app.task(queue="sync")
def setup_tracking(business_id: int) -> None:
    """Counter and goals for a business site, then the account's Metrika list is refreshed and a goal picked."""
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    account = business.ad_account
    services.refresh_balance(account)
    metrika = clients.metrika_client(services.access_token(account, clients.oauth_client()))
    profile = business.profiles.first().data
    with step(business, "tracking", {"site": business.site_url}) as run:
        result = tracking.ensure(business.site_url, business.name, profile.get("contacts") or {}, metrika)
        run.result = {
            "counter_id": result.counter_id,
            "created_counter": result.created_counter,
            "goals": result.created_goals,
        }
    sync_metrika(ad_account_id=account.pk)
    account.refresh_from_db()
    settings_ = dict(business.ad_settings)
    settings_["tracking"] = {"counter_id": result.counter_id, "code": result.code}
    if not settings_.get("goal"):
        settings_["goal"] = ad_settings.pick_goal(
            account.metrika, business.site_url, profile.get("suggested_goals") or []
        )
    business.ad_settings = settings_
    business.save(update_fields=["ad_settings", "updated_at"])
    if business.stage != Business.Stage.COLLECTING:  # a new counter or goals: «Сайт и заявки» is out of date
        from autotarget.businesses.tasks import queue_site_check

        queue_site_check(business)
