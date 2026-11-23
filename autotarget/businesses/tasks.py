from django.conf import settings
from django.db import transaction
from procrastinate.contrib.django import app

from autotarget import clients
from autotarget.pipeline import research
from autotarget.pipeline.runner import step

from .models import Business, Profile, Source

RESEARCH_STEPS = ["collect", "profile"]


def queue_research(business: Business) -> None:
    research_business.configure(queueing_lock=f"research-{business.pk}").defer(business_id=business.pk)


@app.task(queue="pipeline")
def research_business(business_id: int) -> None:
    """Steps 1–2: collect the site and web mentions, build the profile, then wait for the owner's check."""
    business = Business.objects.get(pk=business_id)
    llm = clients.llm_client()

    with step(business, "collect", {"url": business.site_url}) as collect_run:
        found = research.collect(business.site_url, clients.site_crawler(), llm, settings.LLM_MODEL_FAST)
        _save_sources(business, found)
        collect_run.result = {
            "pages": len(found.snapshot.pages),
            "photos": len(found.snapshot.images),
            "blocked_by_robots": found.snapshot.blocked_by_robots,
        }
        collect_run.cost = research.usage_cost(found.search_usage)

    with step(business, "profile", {"sources": collect_run.inputs_hash, "prompt": research.PROFILE_PROMPT}) as run:
        result = research.build_profile(found, llm, settings.LLM_MODEL_SMART)
        with transaction.atomic():
            version = (business.profiles.order_by("-version").values_list("version", flat=True).first() or 0) + 1
            Profile.objects.create(
                business=business, version=version, data=research.profile_data(result, found.snapshot)
            )
            business.name = result.profile.name[:255]
            quick = business.mode == Business.Mode.AUTO  # quick mode trusts the profile and goes on by itself
            business.stage = Business.Stage.SEMANTICS if quick else Business.Stage.PROFILE
            business.save(update_fields=["name", "stage", "updated_at"])
        run.cost = research.usage_cost(result.usage)
    if quick:
        from autotarget.semantics.tasks import queue_semantics

        queue_semantics(business)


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
