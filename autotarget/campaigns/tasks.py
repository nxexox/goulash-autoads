import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict

from django.conf import settings
from django.db import transaction
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.businesses.models import Business
from autotarget.engine.executor import Executor
from autotarget.pipeline import ads, marking, photos, semantics
from autotarget.pipeline.research import usage_cost
from autotarget.pipeline.runner import step
from autotarget.semantics.services import replace_negatives

from .models import AdDraft

log = logging.getLogger(__name__)
ADS_STEPS = ["ads", "photos", "keywords"]
PARALLEL_ADS = 4
QUICK_GROUPS = 8


def queue_ads(business: Business) -> None:
    ads_business.configure(queueing_lock=f"ads-{business.pk}").defer(business_id=business.pk)


@app.task(queue="pipeline")
def ads_business(business_id: int) -> None:
    """Step 7–8 inputs: ads for every selected group, sitelinks and callouts, photos, final keywords."""
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    profile = business.profiles.first().data
    clusters = list(business.clusters.filter(is_selected=True))
    if business.mode == Business.Mode.AUTO:  # spare groups too: the budget can change on the last screen at once
        spare = [
            c
            for c in business.clusters.filter(is_selected=False).order_by("-priority")
            if int(c.forecast.get("clicks", 0)) >= semantics.MIN_GROUP_CLICKS
        ]
        clusters += spare[: max(0, QUICK_GROUPS - len(clusters))]
    services = {s["name"]: s for s in profile.get("services", [])}
    llm = clients.llm_client()

    with step(business, "ads", {"groups": [c.name for c in clusters], "prompt": ads.ADS_PROMPT}) as run:

        def write(cluster):
            return ads.write_ad(
                services.get(cluster.name, {"name": cluster.name}),
                profile,
                llm,
                settings.LLM_MODEL_SMART,
                settings.LLM_MODEL_FAST,
            )

        # each draft is saved as soon as it is written, so the waiting screen fills its ad cards one by one
        AdDraft.objects.filter(cluster__business=business).delete()
        written = {}
        with ThreadPoolExecutor(PARALLEL_ADS) as pool:
            futures = {pool.submit(write, c): c for c in clusters}
            for future in as_completed(futures):
                cluster, result = futures[future], future.result()
                written[cluster.pk] = result
                AdDraft.objects.create(
                    cluster=cluster, titles=result.titles, texts=result.texts, judge_score=result.score
                )
        results = [written[c.pk] for c in clusters]
        pages = [(s.url, s.meta.get("title", "")) for s in business.sources.filter(kind="page")]
        extras, extras_usage = ads.write_extras(
            profile, pages, llm, settings.LLM_MODEL_FAST
        )  # 5.1 leaves callouts empty
        run.result = {"scores": {c.name: r.score for c, r in zip(clusters, results, strict=True)}}
        run.cost = usage_cost(*[u for r in results for u in r.usage], extras_usage)

    with step(business, "photos", {"network": business.ad_settings["placements"].get("network")}) as run:
        picked = []
        if business.ad_settings["placements"].get("network"):
            picked = photos.pick(profile.get("photos", []), clients.site_crawler().fetch_bytes)
        run.result = {"photos": len(picked)}

    with step(business, "keywords", {"groups": [c.name for c in clusters]}) as run:
        token = accounts.access_token(business.ad_account, clients.oauth_client())
        by_service = {c.name: [q.phrase for q in c.queries.order_by("-frequency")] for c in clusters}
        final = semantics.final_keywords(by_service, clients.direct_client(token))
        run.result = {name: len(words) for name, words in final.items()}

    with transaction.atomic():
        for cluster in clusters:
            cluster.keywords = final.get(cluster.name, [])
            cluster.landing_url = _landing(services.get(cluster.name), business.site_url)
        business.clusters.bulk_update(clusters, ["keywords", "landing_url"])
        business.ad_settings = {
            **business.ad_settings,
            "sitelinks": [s.model_dump() for s in extras.sitelinks],
            "callouts": extras.callouts,
            "photos": [asdict(p) for p in picked],
        }
        business.stage = Business.Stage.PREVIEW
        business.save(update_fields=["ad_settings", "stage", "updated_at"])
    sync_advertiser(business_id=business.pk)  # marking data Direct already has — not asked twice


def _landing(service: dict | None, site_url: str) -> str:
    """The service's own page when the profile cites one, otherwise the home page."""
    source = (service or {}).get("source") or ""
    return source if source.startswith("http") else site_url


# --- executor tasks: everything that writes to Direct runs here, never in a view ---------------------------------


@app.task(queue="direct")
def sync_advertiser(business_id: int) -> None:
    """Reads advertiser data from Direct into settings, so the preview knows whether to ask for it."""
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    found = marking.from_direct(executor_for(business).advertiser())
    business.ad_settings = {
        **business.ad_settings,
        "advertiser": asdict(found) if found else None,
        "advertiser_checked": True,
    }
    business.save(update_fields=["ad_settings", "updated_at"])


@app.task(queue="direct")
def set_advertiser(business_id: int, kind: str, inn: str, name: str) -> None:
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    advertiser = marking.Advertiser(kind, inn, name)
    with step(business, "advertiser", {"inn": inn}):
        executor_for(business).set_advertiser(advertiser.tin_type, inn, name)
    business.ad_settings = {**business.ad_settings, "advertiser": asdict(advertiser), "advertiser_checked": True}
    business.save(update_fields=["ad_settings", "updated_at"])


CREATE_STEPS = ["create"]


def queue_create(business: Business, plan_id: int) -> None:
    create_campaign.configure(queueing_lock=f"direct-{business.pk}").defer(business_id=business.pk, plan_id=plan_id)


def queue_action(business: Business, action: str, **params) -> None:
    campaign_action.configure(queueing_lock=f"direct-{business.pk}").defer(
        business_id=business.pk, action=action, params=params
    )


@app.task(queue="direct")
def create_campaign(business_id: int, plan_id: int) -> None:
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    plan = business.plans.get(pk=plan_id)
    with step(business, "create", {"plan": plan.version}) as run:
        campaign_id = executor_for(business).create(plan)
        run.result = {"campaign_id": campaign_id}
    business.stage = Business.Stage.CREATED
    business.save(update_fields=["stage", "updated_at"])
    sync_status(business)


@app.task(queue="direct")
def campaign_action(business_id: int, action: str, params: dict) -> None:
    """launch / pause / resume / budget — the owner's buttons on the campaign screen."""
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    executor = executor_for(business)
    with step(business, action, params):
        if action == "launch":
            executor.launch()
            business.stage = Business.Stage.LAUNCHED
            business.save(update_fields=["stage", "updated_at"])
        elif action == "pause":
            executor.pause()
        elif action == "resume":
            executor.resume()
        elif action == "settings":
            executor.update_settings(business.ad_settings, params["new"], params["negatives"])
            business.ad_settings = params["new"]
            business.save(update_fields=["ad_settings", "updated_at"])
            replace_negatives(business, params["negatives"])
        elif action == "ads":
            executor.update_ads({int(ad_id): copy for ad_id, copy in params["ads"].items()})
            for ad_id, copy in params["ads"].items():
                key = business.platform_objects.get(kind="ad", platform_id=str(ad_id)).local_key
                cluster_id = int(key.split(":")[0].removeprefix("group-"))
                AdDraft.objects.filter(cluster_id=cluster_id).update(
                    titles=copy["titles"], texts=copy["texts"], edited_by_user=True
                )
        elif action == "budget":
            settings_ = business.ad_settings
            start = params.get("start", settings_["start"])  # a renewal starts a new period today
            executor.set_budget(params["budget"], start, params["end"], before=settings_["budget"])
            business.ad_settings = {**settings_, "budget": params["budget"], "start": start, "end": params["end"]}
            business.save(update_fields=["ad_settings", "updated_at"])
    sync_status(business)


@app.periodic(cron="*/10 * * * *")
@app.task(queue="sync")
def sync_all_statuses(timestamp: int) -> None:
    """Moderation results and campaign state for every campaign in Direct, every 10 minutes."""
    for business in Business.objects.filter(stage__in=[Business.Stage.CREATED, Business.Stage.LAUNCHED]):
        try:
            sync_status(business)
        except Exception:  # one broken account must not stop the others
            log.exception("status sync failed for business %s", business.pk)


def sync_status(business: Business) -> None:
    executor = executor_for(business)
    campaign = business.platform_objects.filter(kind="campaign").first()
    if campaign is None:
        return
    direct = executor.direct
    found = direct.call(
        "campaigns",
        "get",
        {
            "SelectionCriteria": {"Ids": [int(campaign.platform_id)]},
            "FieldNames": ["Id", "State", "Status", "StatusClarification"],
        },
        version="v501",
    ).result.get("Campaigns", [])
    if found:
        campaign.last_state = {k: found[0].get(k) for k in ("State", "Status", "StatusClarification")}
        campaign.save(update_fields=["last_state", "updated_at"])
    ads_ = business.platform_objects.filter(kind="ad")
    by_id = {int(a.platform_id): a for a in ads_}
    if by_id:
        result = direct.call(
            "ads",
            "get",
            {"SelectionCriteria": {"Ids": list(by_id)}, "FieldNames": ["Id", "State", "Status", "StatusClarification"]},
            version="v501",
        ).result.get("Ads", [])
        for item in result:
            obj = by_id.get(item["Id"])
            if obj:
                obj.last_state = {k: item.get(k) for k in ("State", "Status", "StatusClarification")}
                obj.save(update_fields=["last_state", "updated_at"])


def executor_for(business: Business) -> Executor:
    token = accounts.access_token(business.ad_account, clients.oauth_client())
    return Executor(business, clients.direct_client(token), clients.site_crawler().fetch_bytes)
