import logging
from urllib.parse import urlparse

from django.conf import settings
from django.db import transaction
from procrastinate.contrib.django import app
from procrastinate.exceptions import AlreadyEnqueued

from autotarget import clients
from autotarget.accounts import services as accounts
from autotarget.core import jobs
from autotarget.core.http import ApiError
from autotarget.pipeline import research
from autotarget.pipeline.runner import step

from .models import Business, Profile, Source, StepRun

log = logging.getLogger(__name__)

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
        result = research.build_profile(
            found, llm, settings.LLM_MODEL_PROFILE, settings.PROFILE_GAPFILL, fallback=settings.LLM_MODEL_SMART
        )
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


# --- «Сайт и заявки»: the pages ads lead to and the Metrika goal, checked in a real browser ---------------------

SITE_CHECK = "site_check"
MAX_PAGES = 6  # the pages of the most important services; the rest usually share them


def queue_site_check(business: Business) -> bool:
    """Not under the campaign's lock: a check takes a minute and must not hold up Direct writes."""
    from procrastinate.contrib.django.models import ProcrastinateJob

    lock = f"site-check-{business.pk}"
    if ProcrastinateJob.objects.filter(queueing_lock=lock, status="todo").exists():  # a failed insert would abort
        return False  # the surrounding transaction, so ask first
    try:
        check_site.configure(queueing_lock=lock).defer(business_id=business.pk)
    except AlreadyEnqueued:
        return False
    return True


def page_for(service: dict | None, site_url: str, ad_url: str | None = None) -> str:
    """Where a service's ads lead: the page the owner gave for ads, the service's own page the profile cites,
    otherwise the home page."""
    if ad_url:
        return ad_url
    source = (service or {}).get("source") or ""
    return source if source.startswith("http") else site_url


def landings(business: Business) -> dict[str, list[str]]:
    """Page → services whose ads lead to it, most important first. Before the ads are written — the pages the
    profile's services will lead to, so the check is ready long before «Проверка и запуск»."""
    pages: dict[str, list[str]] = {}
    for cluster in business.clusters.filter(is_selected=True).exclude(landing_url="").order_by("-priority"):
        pages.setdefault(cluster.landing_url, []).append(cluster.name)
    if not pages:
        profile = business.profiles.first()
        data = profile.data if profile else {}
        for service in data.get("services") or []:
            if service.get("name"):
                url = page_for(service, business.site_url, data.get("ad_url"))
                pages.setdefault(url, []).append(service["name"])
    return dict(list(pages.items())[:MAX_PAGES]) or {business.site_url: []}


def recheck_site_if_pages_changed(business: Business) -> bool:
    """The last check looked at other pages (or there is none): check again."""
    from autotarget.pipeline.runner import latest_runs

    run = latest_runs(business, [SITE_CHECK])[SITE_CHECK]
    checked = {p["url"] for p in (run.result.get("pages") or [])} if run and run.status == StepRun.Status.DONE else None
    if checked == set(landings(business)):
        return False
    return queue_site_check(business)


@app.task(queue="pipeline")
def check_site(business_id: int) -> None:
    """Open the ad pages in a browser, read Metrika's month of goals, judge (`pipeline.site_check`), keep the summary
    in settings: the plan, the create button and the daily loop act on it."""
    from django.utils import timezone

    from autotarget.businesses import ad_settings
    from autotarget.integrations.browser import Browser
    from autotarget.pipeline import site_check

    business = Business.objects.select_related("ad_account").get(pk=business_id)
    metrika = business.ad_account.metrika if business.ad_account else []
    goal = business.ad_settings.get("goal")
    counter = next(iter(ad_settings.site_counters(metrika, business.site_url)), None)
    if goal:  # the goal's counter is the one that must fire, wherever it was picked from
        counter = next((c for c in metrika if c["id"] == goal["counter_id"]), counter)
    vk = (urlparse(business.site_url).hostname or "").removeprefix("www.").removeprefix("m.") in ("vk.com", "vk.ru")
    pages_map = landings(business)
    with step(business, SITE_CHECK, {"pages": pages_map, "goal": goal, "at": timezone.now().isoformat()}) as run:
        if vk:  # VK shows a robot a login wall: the community is read through the API, Metrika is not there
            services = [s for group in pages_map.values() for s in group]
            report = site_check.evaluate_vk(clients.site_crawler().vk_status(business.site_url), services,
                                            business.site_url)  # fmt: skip
            pages, stats, usage = [], None, []
        else:
            with Browser(settings.BROWSER_EXECUTABLE) as browser:
                pages = [site_check.Page(url, services, browser.probe(url)) for url, services in pages_map.items()]
            stats, clicks_visits = _metrika_facts(business, counter, goal) if counter else (None, None)
            report = site_check.evaluate(pages, counter, goal, stats, clicks_visits=clicks_visits)
            usage = _advice(business, report, pages)
        run.result = {**report.as_dict(), "pages": _pages(business, pages), "visits": stats[0] if stats else None}
        run.cost = research.usage_cost(*usage) if usage else {}

    previous = business.ad_settings.get("site_check") or {}
    serious = [f for f in report.findings if f.level in ("block", "tracking")]
    codes = sorted({f.code for f in serious})
    with transaction.atomic():
        business = Business.objects.select_for_update().get(pk=business_id)
        settings_ = {
            **business.ad_settings,
            "site_check": {
                **report.summary(),
                "codes": codes,
                "problems": len(serious),
                "at": timezone.now().isoformat(),
            },
        }
        profile = business.profiles.first()
        if profile and ad_settings.ready(settings_):  # our suggested goal turned out to count visits: suggest another
            ad_settings.refresh_goal(settings_, profile.data, metrika, business.site_url)
        business.ad_settings = settings_
        business.save(update_fields=["ad_settings", "updated_at"])
    if business.stage in (Business.Stage.CREATED, Business.Stage.LAUNCHED) and not business.ad_settings.get(
        "simulated"
    ):
        broken = bool(report.tracking_broken)
        if business.ad_settings.get("goal") and broken != bool(business.ad_settings.get("strategy_clicks")):
            from autotarget.campaigns.tasks import queue_action

            queue_action(business, "tracking")  # the executor switches the strategy; only it writes to Direct
    if business.stage == Business.Stage.LAUNCHED and serious and codes != previous.get("codes"):
        from autotarget.campaigns.journal import log_change

        log_change(business, "site_check", reason_code="site_problems", actor="system",
                   reason_params={"summary": "; ".join(f.title for f in serious[:2])})  # fmt: skip


def _metrika_facts(business: Business, counter: dict, goal: dict | None):
    """A month of visits and goal reaches; after launch also the week's ad visits against our clicks."""
    from datetime import timedelta

    from django.utils import timezone

    from autotarget.pipeline.site_check import REQUEST_GOAL_TYPES

    wanted = [g["id"] for g in counter.get("goals") or [] if g["type"] in REQUEST_GOAL_TYPES]
    if goal and goal["goal_id"] not in wanted:
        wanted.insert(0, goal["goal_id"])
    try:
        client = clients.metrika_client(accounts.access_token(business.ad_account, clients.oauth_client()))
        stats = client.goal_reaches(counter["id"], wanted)
    except ApiError:
        return None, None  # no statistics: the page facts still stand
    clicks_visits = None
    if business.stage == Business.Stage.LAUNCHED:
        today = timezone.localdate()
        week = business.stats.filter(date__gte=today - timedelta(days=7), date__lt=today)
        try:
            clicks_visits = (sum(week.values_list("clicks", flat=True)), client.ad_visits(counter["id"], 7))
        except ApiError:
            pass
    return stats, clicks_visits


def _advice(business: Business, report, pages) -> list:
    from autotarget.pipeline import ads, site_check

    profile = business.profiles.first()
    try:
        return site_check.advise(
            report,
            pages,
            ads.business_brief(profile.data) if profile else "",
            clients.llm_client(business, "site"),
            settings.LLM_MODEL_FAST,
        )
    except Exception:  # advice is optional; the measured facts are the result
        log.exception("site advice failed for business %s", business.pk)
        return []


def _pages(business: Business, pages) -> list[dict]:
    """What was opened, with the first screen on a phone saved for the owner to see."""
    from hashlib import sha1

    folder = settings.MEDIA_ROOT / "site_check" / str(business.pk)
    out = []
    for page in pages:
        shot = ""
        if page.probe.screenshot:
            folder.mkdir(parents=True, exist_ok=True)
            name = f"{sha1(page.url.encode()).hexdigest()[:12]}.jpg"
            (folder / name).write_bytes(page.probe.screenshot)
            shot = f"{settings.MEDIA_URL}site_check/{business.pk}/{name}"
        out.append(
            {
                "url": page.url,
                "services": page.services,
                "opened": page.probe.opened,
                "status": page.probe.status,
                "metrika_hits": page.probe.metrika_hits,
                "load_ms": page.probe.mobile.load_ms if page.probe.mobile else None,
                "screenshot": shot,
            }
        )
    return out
