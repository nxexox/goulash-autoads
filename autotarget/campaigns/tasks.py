import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict

from django.conf import settings
from django.db import transaction
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.businesses import ad_settings
from autotarget.businesses.models import Business
from autotarget.businesses.tasks import page_for, recheck_site_if_pages_changed
from autotarget.core import jobs
from autotarget.engine.executor import Executor
from autotarget.pipeline import ad_mix, ads, images, marking, photo_fit, photos, semantics
from autotarget.pipeline.research import usage_cost
from autotarget.pipeline.runner import step
from autotarget.semantics.services import replace_negatives

from . import history
from .models import AdDraft

log = logging.getLogger(__name__)
ADS_STEPS = ["ads", "photos", "images", "keywords"]
PARALLEL_ADS = 4  # ads written at once (each: write, check, maybe a repair); AI Studio allows it
PARALLEL_IMAGES = 3  # groups drawn at once; a picture takes 20–90 s
QUICK_GROUPS = 8


def queue_ads(business: Business) -> None:
    jobs.defer(ads_business, business.pk, f"ads-{business.pk}", business_id=business.pk)


@app.task(queue="pipeline")
def ads_business(business_id: int) -> None:
    """Step 7–8 inputs: ads for every selected group, sitelinks and callouts, photos, final keywords."""
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    profile = ad_settings.local_profile(business.profiles.first().data, business.ad_settings)  # owner's places
    clusters = list(business.clusters.filter(is_selected=True))
    if business.mode == Business.Mode.AUTO:  # spare groups too: the budget can change on the last screen at once
        spare = [
            c
            for c in business.clusters.filter(is_selected=False).order_by("-priority")
            if int(c.forecast.get("clicks", 0)) >= semantics.MIN_GROUP_CLICKS
        ]
        clusters += spare[: max(0, QUICK_GROUPS - len(clusters))]
    services = {s["name"]: s for s in profile.get("services", [])}
    llm = clients.llm_client(business, "ads")

    have = set(AdDraft.objects.filter(cluster__in=clusters).values_list("cluster_id", flat=True))
    todo = [c for c in clusters if c.pk not in have]  # written ads (and the owner's edits) are kept
    models = ad_mix.AdModels.from_settings()
    top = {c.pk: [q.phrase for q in c.queries.order_by("-frequency")[:5]] for c in todo}  # read here, not in threads
    with step(business, "ads", {"groups": [c.name for c in todo], "prompt": ads.ADS_PROMPT}) as run:

        def write(cluster):
            return ad_mix.write_ad(
                services.get(cluster.name, {"name": cluster.name}), profile, llm, models, top[cluster.pk]
            )

        # each draft is saved as soon as it is written, so the waiting screen fills its ad cards one by one
        written = {}
        with ThreadPoolExecutor(PARALLEL_ADS) as pool:
            futures = {pool.submit(write, c): c for c in todo}
            for future in as_completed(futures):
                cluster, result = futures[future], future.result()
                written[cluster.pk] = result
                history.record(
                    AdDraft.objects.create(
                        cluster=cluster, titles=result.titles, texts=result.texts, judge_score=result.score
                    ),
                    history.Source.GENERATED,
                )
        results = [written[c.pk] for c in todo]
        sitelinks, callouts, extras_usage = (
            business.ad_settings.get("sitelinks"),
            business.ad_settings.get("callouts"),
            [],
        )
        if not sitelinks and not callouts:  # written once; the owner edits or rewrites them on the preview
            pages = [(s.url, s.meta.get("title", "")) for s in business.sources.filter(kind="page")]
            extras, usage = ads.write_extras(profile, pages, llm, settings.LLM_MODEL_FAST)  # 5.1 leaves callouts empty
            sitelinks, callouts, extras_usage = [s.model_dump() for s in extras.sitelinks], extras.callouts, [usage]
        run.result = {"scores": {c.name: r.score for c, r in zip(todo, results, strict=True)}}
        run.cost = usage_cost(*[u for r in results for u in r.usage], *extras_usage)

    with step(business, "photos", {"network": business.ad_settings["placements"].get("network")}) as run:
        picked = business.ad_settings.get("photos") or []  # the library and the owner's choices are kept
        if not picked:  # built even without the network placement: the owner may turn it on later
            landings = {c.name: _landing(services.get(c.name), business.site_url) for c in clusters}
            picked = photos.library(
                profile.get("photos", []), profile.get("photo_pages", {}), clients.site_crawler().fetch_bytes, landings
            )
        # which photo fits which ad (CLIP, locally); drawing below is only for services nothing fits
        drafts = {d.cluster.name: d for d in AdDraft.objects.filter(cluster__in=clusters).select_related("cluster")}
        texts = {
            c.name: photo_fit.group_text(c.name, drafts[c.name].titles, drafts[c.name].texts)
            if c.name in drafts
            else c.name
            for c in clusters
        }
        picked = photo_fit.fit(picked, texts, clients.site_crawler().fetch_bytes)
        run.result = {
            "photos": len(picked),
            "bound": sum(bool(p.get("groups")) for p in picked),
            "off": sum(not p.get("enabled", True) for p in picked),
        }

    drawn = list(business.ad_settings.get("images_drawn") or [])
    draw = images.missing(drawn, [c.name for c in clusters], picked) if settings.IMAGES_PER_GROUP else []
    with step(business, "images", {"groups": draw, "prompt": images.SCENE_PROMPT}) as run:
        if draw:  # only groups without photos, one picture each; the owner draws more by button
            painter = clients.llm_client(business, "images")

            def paint(group: str) -> list[dict]:
                return images.generate(
                    business.pk,
                    group,
                    profile,
                    painter,
                    settings.LLM_MODEL_IMAGE_SCENE,
                    settings.LLM_MODEL_IMAGE,
                    settings.IMAGES_PER_GROUP,
                )[0]

            with ThreadPoolExecutor(PARALLEL_IMAGES) as pool:
                for generated in pool.map(paint, draw):
                    picked = picked + generated
            drawn += draw
        run.result = {"groups": len(draw), "pictures": sum(p.get("source") == "generated" for p in picked)}

    need = [c for c in clusters if not c.keywords]
    with step(business, "keywords", {"groups": [c.name for c in need]}) as run:
        final = {c.name: c.keywords for c in clusters if c.keywords}
        if need:
            token = accounts.access_token(business.ad_account, clients.oauth_client())
            by_service = {c.name: [q.phrase for q in c.queries.order_by("-frequency")] for c in need}
            final |= semantics.final_keywords(by_service, clients.direct_client(token))
        run.result = {name: len(words) for name, words in final.items()}

    with transaction.atomic():
        for cluster in clusters:
            cluster.keywords = final.get(cluster.name, [])
            cluster.landing_url = _landing(services.get(cluster.name), business.site_url, profile.get("ad_url"))
        business.clusters.bulk_update(clusters, ["keywords", "landing_url"])
        business.refresh_from_db(fields=["ad_settings"])  # the owner may have changed budget or region meanwhile
        business.ad_settings = {
            **business.ad_settings,
            "sitelinks": sitelinks,
            "callouts": callouts,
            "photos": picked,
            "images_drawn": drawn,
        }
        business.stage = Business.Stage.PREVIEW
        business.save(update_fields=["ad_settings", "stage", "updated_at"])
        Business.objects.filter(pk=business.pk, stale="ads").update(stale="")  # the ads are up to date now
    recheck_site_if_pages_changed(business)  # usually checked already, from the profile's pages
    sync_advertiser(business_id=business.pk)  # marking data Direct already has — not asked twice


def queue_fit_photos(business: Business) -> None:
    jobs.defer(fit_photos, business.pk, f"fit-{business.pk}", business_id=business.pk)


@app.task(queue="pipeline")
def fit_photos(business_id: int) -> None:
    """Scores of every photo against every ad in the campaign — uploaded and drawn ones too; only the scores change,
    the owner's choices of photos and services stay."""
    business = Business.objects.get(pk=business_id)
    clusters = list(business.clusters.filter(is_selected=True))
    drafts = {d.cluster.name: d for d in AdDraft.objects.filter(cluster__in=clusters).select_related("cluster")}
    texts = {
        c.name: photo_fit.group_text(c.name, drafts[c.name].titles, drafts[c.name].texts)
        if c.name in drafts
        else c.name
        for c in clusters
    }
    scored = photo_fit.fit(business.ad_settings.get("photos") or [], texts, clients.site_crawler().fetch_bytes)
    fits = {p["url"]: p["fit"] for p in scored if p.get("fit")}
    business.refresh_from_db(fields=["ad_settings"])  # the owner may have switched photos meanwhile
    library = [  # fit_tried: a photo the model could not read is not queued again on every page load
        {**p, "fit": fits.get(p["url"], p.get("fit")), "fit_tried": True}
        for p in business.ad_settings.get("photos") or []
    ]
    business.ad_settings = {**business.ad_settings, "photos": library}
    business.save(update_fields=["ad_settings", "updated_at"])


_landing = page_for  # the same rule the site check uses before the ads exist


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
    jobs.defer(create_campaign, business.pk, f"direct-{business.pk}", business_id=business.pk, plan_id=plan_id)


def queue_action(business: Business, action: str, **params) -> None:
    if business.ad_settings.get("simulated"):  # nothing in Direct to act on: the screen says so
        return
    jobs.defer(
        campaign_action, business.pk, f"direct-{business.pk}", business_id=business.pk, action=action, params=params
    )


@app.task(queue="direct")
def create_campaign(business_id: int, plan_id: int) -> None:
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    plan = business.plans.get(pk=plan_id)
    with step(business, "create", {"plan": plan.version}) as run:
        campaign_id = executor_for(business).create(plan)
        run.result = {"campaign_id": campaign_id}
    business.refresh_from_db(fields=["ad_settings"])
    clicks = bool(business.ad_settings.get("goal")) and not plan.snapshot["campaign"].get("goal")
    business.ad_settings = {**business.ad_settings, "strategy_clicks": clicks}  # what Direct runs now
    business.stage = Business.Stage.CREATED
    business.save(update_fields=["stage", "ad_settings", "updated_at"])
    sync_status(business)


@app.task(queue="direct")
def campaign_action(business_id: int, action: str, params: dict) -> None:
    """launch / pause / resume / budget — the owner's buttons on the campaign screen."""
    business = Business.objects.select_related("ad_account").get(pk=business_id)
    executor = executor_for(business)
    with step(business, action, params):
        if action == "launch":
            executor.follow_tracking()  # a check after «Создать» may have found Metrika silent
            executor.launch()
            business.stage = Business.Stage.LAUNCHED
            business.save(update_fields=["stage", "updated_at"])
        elif action == "tracking":
            executor.follow_tracking()
        elif action == "pause":
            executor.pause()
        elif action == "resume":
            executor.resume()
        elif action == "settings":
            old, fresh = business.ad_settings, params["new"]
            if (str(old["budget"]), old["end"]) != (str(fresh["budget"]), fresh["end"]):  # a simulation version moved
                executor.set_budget(fresh["budget"], old["start"], fresh["end"], before=old["budget"])
                fresh = {**fresh, "start": old["start"]}
            executor.update_settings(old, fresh, params["negatives"])
            params = {**params, "new": fresh}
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
    for business in Business.objects.filter(stage__in=[Business.Stage.CREATED, Business.Stage.LAUNCHED]).exclude(
        ad_settings__contains={"simulated": True}  # `ad_settings__simulated=True` would drop every real one too
    ):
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
        before = campaign.last_state or {}
        campaign.last_state = {k: found[0].get(k) for k in ("State", "Status", "StatusClarification")}
        campaign.save(update_fields=["last_state", "updated_at"])
        _log_state_change(business, before, campaign.last_state)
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


# Direct changed the campaign's state by itself: the owner sees why shows stopped in the journal
STATE_EVENTS = [
    ("period_ended", lambda st: st.get("State") == "ENDED"),
    ("budget_spent", lambda st: "Бюджет на период исчерпан" in (st.get("StatusClarification") or "")),
    ("no_money", lambda st: "Нет денег" in (st.get("StatusClarification") or "")),
]


def _log_state_change(business: Business, before: dict, after: dict) -> None:
    from autotarget.campaigns.journal import log_change

    for code, happened in STATE_EVENTS:
        if happened(after) and not happened(before):
            log_change(business, "state", reason_code=code, actor="system")
    paused_by_us = business.changes.filter(action="pause").exists()
    if after.get("State") == "SUSPENDED" and before.get("State") == "ON" and not paused_by_us:
        log_change(business, "state", reason_code="suspended_in_direct", actor="system")


def executor_for(business: Business) -> Executor:
    token = accounts.access_token(business.ad_account, clients.oauth_client())
    return Executor(business, clients.direct_client(token), clients.site_crawler().fetch_bytes)


@app.task(queue="direct")
def delete_business(business_id: int) -> None:
    """The owner deletes a campaign: off Direct first (deleted, or stopped and archived), then from the service."""
    business = Business.objects.select_related("ad_account").filter(pk=business_id).first()
    if business is None:
        return
    if business.platform_objects.filter(kind="campaign").exists():
        with step(business, "delete", {}) as run:
            run.result = {"direct": executor_for(business).remove()}
    business.delete()


@app.task(queue="pipeline")
def rewrite(regeneration_id: int) -> None:
    """A rewrite by button, in the background: the block stays greyed out on the screen until this is done."""
    from .models import Regeneration
    from .regenerate import redraw, rewrite_ad, rewrite_extras

    regen = Regeneration.objects.select_related("business").get(pk=regeneration_id)
    status, error = Regeneration.Status.FAILED, ""
    try:
        if regen.target.startswith("ad:"):
            rewrite_ad(AdDraft.objects.get(pk=int(regen.target.removeprefix("ad:"))))
        elif regen.target == "extras":
            rewrite_extras(regen.business)
        elif regen.target.startswith("images:"):
            redraw(regen.business, int(regen.target.removeprefix("images:")), regen.note)
            fit_photos(regen.business_id)  # a drawn picture is judged like any other: the wish may miss
        status = Regeneration.Status.DONE
    except Exception as exc:
        log.exception("rewrite %s failed", regen.target)
        error = str(exc)[:1000]
    finally:  # the screen waits for this status: it is written whatever happened above
        Regeneration.objects.filter(pk=regen.pk).update(status=status, error=error)
