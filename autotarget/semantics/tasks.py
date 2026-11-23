from dataclasses import asdict
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.businesses import ad_settings
from autotarget.businesses.models import Business
from autotarget.pipeline import geo, semantics
from autotarget.pipeline.research import usage_cost
from autotarget.pipeline.runner import step

from .models import Cluster, NegativeKeyword, Query
from .services import select_groups

SEMANTICS_STEPS = ["seeds", "wordstat", "judge", "forecast"]


def queue_semantics(business: Business) -> None:
    semantics_business.configure(queueing_lock=f"semantics-{business.pk}").defer(business_id=business.pk)


@app.task(queue="pipeline")
def semantics_business(business_id: int) -> None:
    """Steps 3–6 for a confirmed profile; ends on the «Реклама и бюджет» screen."""
    business = Business.objects.select_related("user").get(pk=business_id)
    profile = business.profiles.first().data
    account = business.ad_account or business.user.ad_accounts.order_by("connected_at").first()
    token = accounts.access_token(account, clients.oauth_client())
    llm = clients.llm_client()

    with step(business, "seeds", {"profile": profile.get("services"), "prompt": semantics.SEEDS_PROMPT}) as run:
        city = business.brief.get("city") or (profile.get("city") or {}).get("text", "")
        regions = geo.region_options(city, clients.direct_client(token))
        seeds, usage = semantics.generate_seeds(profile, llm, settings.LLM_MODEL_FAST)
        run.result, run.cost = {"seeds": len(seeds), "region": regions[0].name}, usage_cost(usage)

    with step(business, "wordstat", {"seeds": seeds, "region": regions[0].id}) as run:
        candidates = semantics.expand(seeds, [regions[0].id], clients.wordstat_client())
        kept, rejected = semantics.prefilter(candidates)
        run.result = {"found": len(candidates), "kept": len(kept)}

    with step(business, "judge", {"kept": len(kept), "prompt": semantics.JUDGE_PROMPT}) as run:
        judged, usage = semantics.judge(kept, profile, llm, settings.LLM_MODEL_FAST)
        negatives = semantics.negative_words(judged + rejected, profile)
        groups = semantics.groups(judged, negatives)
        run.result = {"groups": {k: len(v) for k, v in groups.items()}, "negatives": len(negatives)}
        run.cost = usage_cost(usage)

    with step(business, "forecast", {"groups": sorted(groups)}) as run:
        forecasts = semantics.forecast_groups(groups, [regions[0].id], clients.live4_client(token))
        run.result = {"groups": len(forecasts)}

    _save(business, account, profile, regions, judged + rejected, negatives, forecasts)


def _save(business, account, profile, regions, judged, negatives, forecasts) -> None:
    selection = semantics.select(forecasts, Decimal(10**9), ad_settings.DEFAULT_DAYS)
    details = semantics.explain_negatives(negatives, judged)
    with transaction.atomic():
        business.queries.all().delete()
        business.clusters.all().delete()
        business.negative_keywords.exclude(source=NegativeKeyword.Source.USER).delete()
        clusters = {
            f.service: Cluster.objects.create(
                business=business, name=f.service, forecast=_json(asdict(f)), priority=f.clicks_per_ruble
            )
            for f in forecasts
        }
        Query.objects.bulk_create(
            [
                Query(
                    business=business,
                    cluster=clusters.get(j.service) if j.label == "relevant" else None,
                    phrase=j.phrase[:512],
                    frequency=j.count,
                    source="wordstat",
                    label=j.label,
                    reason=j.reason,
                )
                for j in judged
            ],
            ignore_conflicts=True,
        )
        NegativeKeyword.objects.bulk_create(
            [
                NegativeKeyword(
                    business=business,
                    phrase=w,
                    source=NegativeKeyword.Source.LLM,
                    category=details[w][0],
                    reason="; ".join(details[w][1]),
                )
                for w in negatives
            ],
            ignore_conflicts=True,
        )
        if not business.ad_settings:  # keep the owner's earlier choices on a re-run
            business.ad_settings = ad_settings.defaults(
                profile,
                geo.as_dicts(regions),
                account.metrika,
                business.site_url,
                semantics.round_budget(selection.recommended),
                timezone.localdate(),
            )
        business.ad_account = account
        business.stage = Business.Stage.PARAMETERS
        if business.mode == Business.Mode.AUTO:
            business.ad_settings = quick_settings(business, profile, account.metrika)
            select_groups(business, business.ad_settings, at_least_one=True)
            business.stage = Business.Stage.ADS
        business.save(update_fields=["ad_settings", "ad_account", "stage", "updated_at"])
    if business.stage == Business.Stage.ADS:
        from autotarget.campaigns.tasks import queue_ads

        queue_ads(business)


def quick_settings(business: Business, profile: dict, metrika: list[dict]) -> dict:
    """Quick mode: the owner's budget and result on top of the defaults; a month from tomorrow."""
    from autotarget.businesses.forms import RESULTS

    brief, settings_ = business.brief, dict(business.ad_settings)
    actions = RESULTS.get(brief.get("result"), RESULTS["form"])[1]
    settings_["budget"] = brief.get("budget") or settings_["budget"]
    settings_["goal"] = (
        ad_settings.pick_goal(metrika, business.site_url, actions + (profile.get("suggested_goals") or []))
        if actions
        else None  # «переходы на сайт»: clicks, no goal
    )
    return ad_settings.remember_suggestion(settings_)


def _json(data: dict) -> dict:
    return {k: str(v) if isinstance(v, Decimal) else v for k, v in data.items()}
