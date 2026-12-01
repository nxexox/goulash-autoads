"""Rewrites by button: one ad, the sitelinks and callouts, the whole profile — within a per-account limit."""

from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from autotarget import clients
from autotarget.businesses import ad_settings
from autotarget.businesses.models import Business
from autotarget.pipeline import ad_mix, ads, images

from . import history
from .models import AdDraft, Regeneration

WINDOW = timedelta(hours=24)


def left(business: Business) -> int:
    """Rewrites still allowed in the last 24 hours for the business's ad account (or for the business, if none)."""
    since = timezone.now() - WINDOW
    used = Regeneration.objects.filter(created_at__gte=since).exclude(status=Regeneration.Status.FAILED)  # not counted
    used = used.filter(ad_account=business.ad_account) if business.ad_account else used.filter(business=business)
    return max(0, settings.REGENERATIONS_PER_DAY - used.count())


STALE = timedelta(minutes=10)  # a rewrite still «running» after this has died with its worker


def start(business: Business, kind: str, target: str = "") -> Regeneration | None:
    """Counts the rewrite against the limit and marks its block busy; None when the limit is spent or the same
    block is already being rewritten."""
    if left(business) <= 0 or (target and target in running(business)):
        return None
    status = Regeneration.Status.RUNNING if target else Regeneration.Status.DONE
    return Regeneration.objects.create(
        business=business, ad_account=business.ad_account, kind=kind, target=target, status=status
    )


def running(business: Business) -> set[str]:
    """Blocks being rewritten now: the screen greys them out and polls until they are done."""
    since = timezone.now() - STALE
    rows = Regeneration.objects.filter(business=business, status=Regeneration.Status.RUNNING, created_at__gte=since)
    return set(rows.values_list("target", flat=True))


def rewrite_ad(draft: AdDraft) -> AdDraft:
    business = draft.cluster.business
    profile = ad_settings.local_profile(business.profiles.first().data, business.ad_settings)  # owner's places
    service = next(
        (s for s in profile.get("services", []) if s["name"] == draft.cluster.name), {"name": draft.cluster.name}
    )
    queries = [q.phrase for q in draft.cluster.queries.order_by("-frequency")[:5]]
    llm = clients.llm_client(business, "rewrite")
    result = ad_mix.write_ad(service, profile, llm, ad_mix.AdModels.from_settings(), queries)
    history.ensure_baseline(draft)
    draft.titles, draft.texts, draft.judge_score, draft.edited_by_user = (
        result.titles,
        result.texts,
        result.score,
        False,
    )
    draft.save(update_fields=["titles", "texts", "judge_score", "edited_by_user"])
    history.record(draft, history.Source.REWRITE)
    return draft


def rewrite_extras(business: Business) -> None:
    profile = ad_settings.local_profile(business.profiles.first().data, business.ad_settings)  # owner's places
    pages = [(s.url, s.meta.get("title", "")) for s in business.sources.filter(kind="page")]
    before = ads.Extras(
        sitelinks=[ads.Sitelink(**{"description": "", **s}) for s in business.ad_settings.get("sitelinks") or []],
        callouts=business.ad_settings.get("callouts") or [],
    )
    extras, _ = ads.write_extras(
        profile, pages, clients.llm_client(business, "rewrite"), settings.LLM_MODEL_FAST, before=before
    )
    business.refresh_from_db(fields=["ad_settings"])  # the owner may have saved other settings meanwhile
    business.ad_settings = {
        **business.ad_settings,
        "sitelinks": [s.model_dump() for s in extras.sitelinks],
        "callouts": extras.callouts,
    }
    business.save(update_fields=["ad_settings", "updated_at"])


def redraw(business: Business, cluster_id: int, wish: str = "") -> None:
    """Two new pictures for one group by button, with the owner's optional wish: added to the library next to the
    old ones (the owner picks); a refused wish is shown next to the button."""
    cluster = business.clusters.get(pk=cluster_id)
    profile = ad_settings.local_profile(business.profiles.first().data, business.ad_settings)  # owner's places
    llm = clients.llm_client(business, "redraw")
    drawn, refused = images.generate(
        business.pk, cluster.name, profile, llm, settings.LLM_MODEL_IMAGE_SCENE, settings.LLM_MODEL_IMAGE, 1, wish
    )  # one picture per press: the owner presses again for another
    if refused:  # nothing drawn: the owner fixes the wish (it stays in the form) and tries again, not counted
        raise RuntimeError(f"пожелание не подходит для рекламы: {refused}")
    if not drawn:
        raise RuntimeError("модель не нарисовала ни одной картинки")
    business.refresh_from_db(fields=["ad_settings"])
    library = list(business.ad_settings.get("photos") or [])
    groups = list(business.ad_settings.get("images_drawn") or [])
    business.ad_settings = {
        **business.ad_settings,
        "photos": drawn + library,  # new pictures first, so the owner sees them
        "images_drawn": groups + ([cluster.name] if cluster.name not in groups else []),
        "image_wish_refused": {"group": cluster.name, "wish": wish, "why": refused} if refused else {},
    }
    business.save(update_fields=["ad_settings", "updated_at"])
