from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.businesses import ad_settings
from autotarget.businesses.models import Business
from autotarget.businesses.tasks import queue_site_check
from autotarget.core import jobs
from autotarget.pipeline import geo, semantics
from autotarget.pipeline.research import usage_cost
from autotarget.pipeline.runner import step

from .models import Cluster, NegativeKeyword, Query
from .services import select_groups

SEMANTICS_STEPS = ["seeds", "wordstat", "judge", "forecast"]


def queue_semantics(business: Business) -> None:
    jobs.defer(semantics_business, business.pk, f"semantics-{business.pk}", business_id=business.pk)
    queue_site_check(business)  # the profile is confirmed: its pages are checked while queries are picked


@app.task(queue="pipeline")
def semantics_business(business_id: int) -> None:
    """Steps 3–6 for a confirmed profile; ends on the «Реклама и бюджет» screen."""
    business = Business.objects.select_related("user").get(pk=business_id)
    profile = business.profiles.first().data
    account = business.ad_account or business.user.ad_accounts.order_by("connected_at").first()
    token = accounts.access_token(account, clients.oauth_client())
    llm = clients.llm_client(business, "semantics")

    with step(business, "seeds", {"profile": profile.get("services"), "prompt": semantics.SEEDS_PROMPT}) as run:
        city = business.brief.get("city") or (profile.get("city") or {}).get("text", "")
        regions = geo.region_options(city, clients.direct_client(token))
        picked = ad_settings.owner_regions(business.ad_settings)  # the owner chose other places: search there
        search_in = [r["id"] for r in picked] or [regions[0].id]
        seeds, usage = semantics.generate_seeds(profile, llm, settings.LLM_MODEL_FAST)
        names = ", ".join(r["name"] for r in picked) or regions[0].name
        run.result, run.cost = {"seeds": len(seeds), "region": names}, usage_cost(usage)

    with step(business, "wordstat", {"seeds": seeds, "regions": search_in}) as run:
        candidates = semantics.expand(seeds, search_in, clients.wordstat_client(business, "semantics"))
        kept, rejected = semantics.prefilter(candidates)
        run.result = {"found": len(candidates), "kept": len(kept)}

    with step(business, "judge", {"kept": len(kept), "prompt": semantics.JUDGE_PROMPT}) as run:
        # «свой город» for the judge = the places the ads show in
        judged, usage = semantics.judge(
            kept, ad_settings.local_profile(profile, business.ad_settings), llm, settings.LLM_MODEL_FAST
        )
        negatives = semantics.negative_words(judged + rejected, profile)
        groups = semantics.groups(judged, negatives)
        run.result = {"groups": {k: len(v) for k, v in groups.items()}, "negatives": len(negatives)}
        run.cost = usage_cost(usage)

    with step(business, "forecast", {"groups": sorted(groups)}) as run:
        forecasts = semantics.forecast_groups(groups, search_in, clients.live4_client(token))
        run.result = {"groups": len(forecasts)}

    _save(business, account, profile, regions, judged + rejected, negatives, forecasts)
    business.refresh_from_db(fields=["ad_settings"])
    business.ad_settings = {
        **business.ad_settings,
        "search_log": search_log(seeds, candidates, judged + rejected),
        "searched_in": {"key": ",".join(map(str, sorted(search_in))), "names": names},
    }
    business.save(update_fields=["ad_settings"])


def queue_recheck(business: Business) -> None:
    jobs.defer(recheck_region, business.pk, f"recheck-{business.pk}", business_id=business.pk)


@app.task(queue="pipeline")
def recheck_region(business_id: int) -> None:
    """The owner picked other places after the queries were found: a quick fix instead of a new search (~20 s).
    Queries about other cities leave the groups, the forecast and the budget split are recomputed for the new
    places. Finding local queries is the owner's choice (the «Подобрать» button = the full search)."""
    business = Business.objects.select_related("user", "ad_account").get(pk=business_id)
    try:
        _recheck(business)
    finally:  # even on a failure the owner gets the notice back with the full search as a way out
        searched = (business.ad_settings.get("searched_in") or {}).get("key")
        now = ad_settings.region_key(ad_settings.chosen_regions(business.ad_settings))
        Business.objects.filter(pk=business.pk, stale="recheck").update(stale="" if now == searched else "region")


def _recheck(business: Business) -> None:
    settings_ = business.ad_settings
    regions = [r["id"] for r in ad_settings.chosen_regions(settings_)]
    searched = (settings_.get("searched_in") or {}).get("key")
    account = business.ad_account or business.user.ad_accounts.order_by("connected_at").first()
    token = accounts.access_token(account, clients.oauth_client())
    queries = list(business.queries.filter(label=Query.Label.RELEVANT, cluster__isnull=False))
    if ad_settings.region_key(ad_settings.chosen_regions(settings_)) != searched:
        profile = ad_settings.local_profile(business.profiles.first().data, settings_)
        with step(business, "recheck", {"regions": regions, "queries": len(queries)}) as run:
            judged, usage = semantics.judge(
                [semantics.Candidate(q.phrase, q.frequency, "") for q in queries],
                profile,
                clients.llm_client(business, "semantics"),
                settings.LLM_MODEL_FAST,
            )
            other_city = {j.phrase for j in judged if j.label == "irrelevant" and j.category == "geo"}
            gone = [q for q in queries if q.phrase in other_city]
            for q in gone:
                q.label, q.cluster, q.reason = Query.Label.IRRELEVANT, None, "другой город"
            Query.objects.bulk_update(gone, ["label", "cluster", "reason"])
            kept = [semantics.Judged(q.phrase, q.frequency, "relevant", "x") for q in queries if q not in gone]
            words = semantics.negative_words(
                kept + [semantics.Judged(q.phrase, q.frequency, "irrelevant", None) for q in gone],
                profile,
                min_count=0,
                min_phrases=1,
            )
            NegativeKeyword.objects.bulk_create(
                [
                    NegativeKeyword(
                        business=business,
                        phrase=w,
                        source=NegativeKeyword.Source.LLM,
                        category="geo",
                        reason="запросы про другие города",
                    )
                    for w in words
                ],
                ignore_conflicts=True,
            )
            run.result, run.cost = {"other_city": len(gone), "negatives": len(words)}, usage_cost(usage)
    clusters = list(business.clusters.all())
    by_cluster: dict[int, list] = {}
    for q in business.queries.filter(label=Query.Label.RELEVANT, cluster__isnull=False).order_by("-frequency"):
        by_cluster.setdefault(q.cluster_id, []).append(semantics.Judged(q.phrase, q.frequency, "relevant", None))
    live4 = clients.live4_client(token)
    for c in clusters:
        items = by_cluster.get(c.pk, [])
        if items:
            f = semantics.forecast_groups({c.name: items}, regions, live4)[0]
        else:
            f = semantics.GroupForecast(c.name, 0, 0, 0, Decimal(0), Decimal(0))
        c.forecast, c.priority = _json(asdict(f)), f.clicks_per_ruble
    Cluster.objects.bulk_update(clusters, ["forecast", "priority"])
    select_groups(business, settings_, at_least_one=business.mode == Business.Mode.AUTO, among=clusters)


def search_log(seeds, candidates, judged) -> dict:
    """How the queries were found, per service — the owner can check it in Wordstat: the starting phrases, what each
    brought, and how many queries stayed with this service, went to another one or were not about the business."""
    verdict = {j.phrase: j for j in judged}
    log: dict[str, dict] = {}
    for phrase, service in seeds:
        found = sorted((c for c in candidates if c.seed == phrase), key=lambda c: -c.count)
        mine = [verdict.get(c.phrase) for c in found]
        entry = log.setdefault(service, {"seeds": [], "kept": 0, "other": 0, "rejected": 0})
        entry["seeds"].append({"phrase": phrase, "found": len(found), "top": [c.phrase for c in found[:3]]})
        entry["kept"] += sum(1 for j in mine if j and j.label != "irrelevant" and j.service == service)
        entry["other"] += sum(1 for j in mine if j and j.label != "irrelevant" and j.service not in (None, service))
        entry["rejected"] += sum(1 for j in mine if not j or j.label == "irrelevant")
    return log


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
        if ad_settings.ready(business.ad_settings) and not ad_settings.owner_regions(business.ad_settings):
            # the region was never picked by the owner: it follows the (possibly changed) city
            options = geo.as_dicts(regions) or [ad_settings.RUSSIA]
            business.ad_settings = ad_settings.remember_suggestion(
                {**business.ad_settings, "regions": options[:1], "region_options": options}
            )
        fresh = not ad_settings.ready(business.ad_settings)
        if fresh:  # keep the owner's earlier choices on a re-run
            checked = {k: v for k, v in business.ad_settings.items() if k == "site_check"}  # ran on the profile
            business.ad_settings = {
                **ad_settings.defaults(
                    profile,
                    geo.as_dicts(regions),
                    account.metrika,
                    business.site_url,
                    semantics.round_budget(selection.recommended),
                    timezone.localdate(),
                ),
                **checked,
            }
            if checked:  # a goal the check found counting visits is not suggested
                ad_settings.refresh_goal(business.ad_settings, profile, account.metrika, business.site_url)
        business.ad_account = account
        business.stage = Business.Stage.PARAMETERS
        business.stale = ""  # recomputed just now
        if business.mode == Business.Mode.AUTO or (fresh and business.brief):
            # the answers of the first form: always in the simple mode, once (as a starting point) in the expert one
            business.ad_settings = quick_settings(business, profile, account.metrika)
        if business.mode == Business.Mode.AUTO:
            business.stage = to_simple(business)
        # the site check runs alongside and may have finished meanwhile: its result is not overwritten
        latest = Business.objects.filter(pk=business.pk).values_list("ad_settings", flat=True).first() or {}
        if "site_check" in latest:
            business.ad_settings = {**business.ad_settings, "site_check": latest["site_check"]}
        business.save(update_fields=["ad_settings", "ad_account", "stage", "stale", "updated_at"])
    if business.stage == Business.Stage.ADS:
        from autotarget.campaigns.tasks import queue_ads

        queue_ads(business)


def to_simple(business: Business) -> str:
    """Simple mode needs no parameters screen: the service picks the groups and goes on to the ads."""
    select_groups(business, business.ad_settings, at_least_one=True)
    return Business.Stage.ADS


def quick_settings(business: Business, profile: dict, metrika: list[dict]) -> dict:
    """The first form's answers (budget, period, result) on top of the defaults."""
    from autotarget.businesses.forms import RESULTS

    brief, settings_ = business.brief, dict(business.ad_settings)
    actions = RESULTS.get(brief.get("result"), RESULTS["form"])[1]
    settings_["budget"] = brief.get("budget") or settings_["budget"]
    if brief.get("start") and brief.get("end"):  # the owner chose the period on the first form (checked there)
        start, end = date.fromisoformat(brief["start"]), date.fromisoformat(brief["end"])
        late = (timezone.localdate() - start).days
        if late > 0:  # prepared later than planned: the same length from today
            start, end = start + timedelta(days=late), end + timedelta(days=late)
        settings_["start"], settings_["end"] = start.isoformat(), end.isoformat()
    else:  # older drafts: a month, shorter for a small budget so each day gets Direct's 50 ₽ minimum
        days = min(ad_settings.DEFAULT_DAYS, int(Decimal(settings_["budget"]) / ad_settings.MIN_DAILY_BUDGET))
        if days < ad_settings.DEFAULT_DAYS:
            start = date.fromisoformat(settings_["start"])
            settings_["end"] = (start + timedelta(days=max(days, 1) - 1)).isoformat()
    settings_["goal"] = (
        ad_settings.pick_goal(metrika, business.site_url, actions + (profile.get("suggested_goals") or []))
        if actions
        else None  # «переходы на сайт»: clicks, no goal
    )
    return ad_settings.remember_suggestion(settings_)


def _json(data: dict) -> dict:
    return {k: str(v) if isinstance(v, Decimal) else v for k, v in data.items()}
