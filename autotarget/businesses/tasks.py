from django.conf import settings
from django.db import transaction
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.core import jobs
from autotarget.core.http import ApiError
from autotarget.pipeline import research
from autotarget.pipeline.runner import step

from .models import Business, Profile, Source

RESEARCH_STEPS = ["collect", "profile"]


def queue_research(business: Business) -> None:
    jobs.defer(research_business, business.pk, f"research-{business.pk}", business_id=business.pk)


@app.task(queue="pipeline")
def research_business(business_id: int) -> None:
    """Steps 1–2: collect the site and web mentions, build the profile, then wait for the owner's check."""
    business = Business.objects.select_related("user").get(pk=business_id)
    llm = clients.llm_client(business, "research")

    with step(business, "collect", {"url": business.site_url}) as collect_run:
        found = research.collect(
            business.site_url, clients.site_crawler(), llm, settings.LLM_MODEL_FAST, _direct(business)
        )
        _save_sources(business, found)
        collect_run.result = {
            "pages": len(found.snapshot.pages),
            "photos": len(found.snapshot.images),
            "blocked_by_robots": found.snapshot.blocked_by_robots,
            "organizations": len(found.organizations),
        }
        collect_run.cost = research.usage_cost(found.search_usage)

    inputs = {
        "sources": collect_run.inputs_hash,
        "prompt": research.PROFILE_PROMPT,
        "model": settings.LLM_MODEL_PROFILE,
    }
    with step(business, "profile", inputs) as run:
        result = research.build_profile(found, llm, settings.LLM_MODEL_PROFILE, settings.PROFILE_GAPFILL)
        with transaction.atomic():
            version = (business.profiles.order_by("-version").values_list("version", flat=True).first() or 0) + 1
            Profile.objects.create(
                business=business,
                version=version,
                data=research.profile_data(result, found.snapshot, found.organizations),
            )
            business.name = result.profile.name[:255]
            business.stage = Business.Stage.PROFILE  # both modes: the owner checks what we understood first
            business.save(update_fields=["name", "stage", "updated_at"])
        run.cost = research.usage_cost(result.usage)


def _direct(business: Business):
    """The advertiser's Direct account, to find the business's cards in the Yandex directory; none — no lookup."""
    account = business.ad_account or business.user.ad_accounts.order_by("connected_at").first()
    if account is None:
        return None
    try:
        return clients.direct_client(accounts.access_token(account, clients.oauth_client()))
    except ApiError:  # a token that cannot be refreshed: the lookup is optional, the reconnect banner shows it
        return None


def _save_sources(business: Business, found: research.Research) -> None:
    with transaction.atomic():
        business.sources.all().delete()
        Source.objects.bulk_create(
            [
                Source(business=business, kind=Source.Kind.PAGE, url=p.url, content=p.text, meta={"title": p.title})
                for p in found.snapshot.pages
            ]
            + [Source(business=business, kind=Source.Kind.PHOTO, url=u) for u in found.snapshot.images]
            + (
                [Source(business=business, kind=Source.Kind.SEARCH, url=found.snapshot.url, content=found.search_text)]
                if found.search_text
                else []
            )
        )
