from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict

from django.conf import settings
from django.db import transaction
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.businesses.models import Business
from autotarget.pipeline import ads, photos, semantics
from autotarget.pipeline.research import usage_cost
from autotarget.pipeline.runner import step

from .models import AdDraft

ADS_STEPS = ["ads", "photos", "keywords"]
PARALLEL_ADS = 4


def queue_ads(business: Business) -> None:
    ads_business.configure(queueing_lock=f"ads-{business.pk}").defer(business_id=business.pk)


@app.task(queue="pipeline")
def ads_business(business_id: int) -> None:
    """Step 7–8 inputs: ads for every selected group, sitelinks and callouts, photos, final keywords."""
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    profile = business.profiles.first().data
    clusters = list(business.clusters.filter(is_selected=True))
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

        with ThreadPoolExecutor(PARALLEL_ADS) as pool:
            results = list(pool.map(write, clusters))
        pages = [(s.url, s.meta.get("title", "")) for s in business.sources.filter(kind="page")]
        extras, extras_usage = ads.write_extras(
            profile, pages, llm, settings.LLM_MODEL_FAST
        )  # 5.1 leaves callouts empty
        with transaction.atomic():
            AdDraft.objects.filter(cluster__business=business).delete()
            AdDraft.objects.bulk_create(
                [
                    AdDraft(cluster=c, titles=r.titles, texts=r.texts, judge_score=r.score)
                    for c, r in zip(clusters, results, strict=True)
                ]
            )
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


def _landing(service: dict | None, site_url: str) -> str:
    """The service's own page when the profile cites one, otherwise the home page."""
    source = (service or {}).get("source") or ""
    return source if source.startswith("http") else site_url
