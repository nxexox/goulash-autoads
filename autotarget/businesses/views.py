"""Wizard screens. Work happens in the worker; views only read state and enqueue steps (no external calls here)."""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from autotarget.accounts.services import current_account
from autotarget.accounts.tasks import setup_tracking
from autotarget.campaigns.models import AdDraft
from autotarget.campaigns.tasks import ADS_STEPS, CREATE_STEPS, queue_ads, queue_create, set_advertiser
from autotarget.pipeline import ads, geo, marking, plan, semantics
from autotarget.pipeline.runner import latest_runs, progress
from autotarget.semantics import services as negative_words
from autotarget.semantics.services import selection as group_selection
from autotarget.semantics.tasks import SEMANTICS_STEPS, queue_semantics

from . import ad_settings, wizard
from .forms import RESULTS, SiteForm
from .models import Business, Profile, StepRun
from .profile_form import ProfileEditor
from .tasks import RESEARCH_STEPS, queue_research

STEP_TITLES = {
    "collect": "Изучаем сайт и ищем отзывы о вас",
    "profile": "Составляем описание бизнеса",
    "seeds": "Подбираем, как люди ищут ваши услуги",
    "wordstat": "Смотрим статистику запросов в Яндексе",
    "judge": "Отбираем подходящие запросы и убираем лишние",
    "forecast": "Считаем, сколько стоит реклама",
    "ads": "Пишем объявления и проверяем их",
    "photos": "Подбираем фото с вашего сайта",
    "keywords": "Убираем повторы в запросах",
    "create": "Создаём кампанию, группы, запросы и объявления в Директе",
}
RUNNING_STAGES = {
    Business.Stage.COLLECTING: RESEARCH_STEPS,
    Business.Stage.SEMANTICS: SEMANTICS_STEPS,
    Business.Stage.ADS: ADS_STEPS,
    Business.Stage.CREATING: CREATE_STEPS,
}
RETRY = {
    Business.Stage.COLLECTING: queue_research,
    Business.Stage.SEMANTICS: queue_semantics,
    Business.Stage.ADS: queue_ads,
    Business.Stage.CREATING: lambda business: queue_create(business, business.plans.order_by("-version").first().pk),
}


@login_required
def business_list(request):
    businesses = request.user.businesses.order_by("-updated_at")
    account = current_account(request)
    if account:
        businesses = businesses.filter(ad_account=account)
    view = wizard.overview(businesses)
    query = request.GET.get("q", "").strip().lower()
    shown = view.cards
    if query:
        shown = [c for c in shown if query in str(c.business).lower() or query in c.business.site_url.lower()]
    tab = request.GET.get("tab", "all")
    shown = [c for c in shown if tab == "all" or c.group == tab]
    tabs = [(key, title, sum(1 for c in view.cards if key == "all" or c.group == key)) for key, title in wizard.GROUPS]
    return render(
        request,
        "businesses/list.html",
        {
            "view": view,
            "cards": shown,
            "tabs": tabs,
            "tab": tab,
            "query": query,
            "form": SiteForm(user=request.user, initial=_account_initial(request)),
        },
    )


@login_required
def business_new(request):
    form = SiteForm(request.POST or None, user=request.user, initial=_account_initial(request))
    if request.method == "POST" and form.is_valid():
        business = form.save(commit=False)
        business.user = request.user
        business.save()
        queue_research(business)
        return redirect("business_detail", pk=business.pk)
    return render(request, "businesses/new.html", {"form": form, "wizard_step": 1})


@login_required
def business_detail(request, pk: int):
    """Routes to the screen of the current stage."""
    business = _own(request, pk)
    if business.stage == Business.Stage.PROFILE:
        return redirect("business_profile", pk=pk)
    if business.stage in RUNNING_STAGES:
        return render(request, "businesses/progress.html", _progress_context(business))
    if business.stage == Business.Stage.PARAMETERS:
        return redirect("business_params", pk=pk)
    if business.stage == Business.Stage.PREVIEW:
        return redirect("business_preview", pk=pk)
    if business.stage in (Business.Stage.CREATED, Business.Stage.LAUNCHED):
        return redirect("business_campaign", pk=pk)
    return render(request, "businesses/next_stage.html", {"business": business, "wizard_step": 3})


@login_required
def business_progress(request, pk: int):
    """HTMX poll: the step list, or a redirect header once the profile is ready."""
    business = _own(request, pk)
    if business.stage not in RUNNING_STAGES:
        response = HttpResponse()
        response["HX-Redirect"] = reverse("business_detail", args=[pk])
        return response
    return render(request, "businesses/_progress.html", _progress_context(business))


@login_required
@require_POST
def business_retry(request, pk: int):
    business = _own(request, pk)
    retry = RETRY.get(business.stage)
    if retry:
        retry(business)
    return redirect("business_detail", pk=pk)


@login_required
def business_profile(request, pk: int):
    business = _own(request, pk)
    profile = business.profiles.first()
    if profile is None:
        return redirect("business_detail", pk=pk)
    if request.method == "POST":
        editor = ProfileEditor.from_post(request.POST, profile.data)
        if not editor.errors:
            with transaction.atomic():
                Profile.objects.create(
                    business=business,
                    version=profile.version + 1,
                    data=editor.to_data(profile.data),
                    edited_by_user=True,
                )
                business.name = editor.name[:255]
                business.stage = Business.Stage.SEMANTICS
                business.save(update_fields=["name", "stage", "updated_at"])
            queue_semantics(business)
            return redirect("business_detail", pk=pk)
    else:
        editor = ProfileEditor.from_data(profile.data)
    return render(
        request,
        "businesses/profile.html",
        {
            "business": business,
            "editor": editor,
            "contacts": profile.data.get("contacts", {}),
            "photos": profile.data.get("photos", [])[:8],
            "site_read": profile.data.get("site_read"),
            "blocked_by_robots": profile.data.get("blocked_by_robots"),
            "wizard_step": 1,
        },
    )


@login_required
def business_params(request, pk: int):
    """«Реклама и бюджет»: where, when, what counts as a result, how much — and which groups the budget covers."""
    business = _own(request, pk)
    if not business.ad_settings:
        return redirect("business_detail", pk=pk)
    metrika = business.ad_account.metrika if business.ad_account else []
    clusters = list(business.clusters.order_by("-priority"))
    settings, errors = business.ad_settings, []
    if request.method == "POST":
        settings, errors = ad_settings.parse(
            request.POST,
            with_region(request.POST, business.ad_settings),
            metrika,
            {c.pk: c.name for c in clusters},
            timezone.localdate(),
        )
        negatives = negative_words.parse_lines(request.POST.get("negatives", ""))
        if not errors:
            with transaction.atomic():
                business.ad_settings = settings
                business.stage = Business.Stage.ADS
                business.save(update_fields=["ad_settings", "stage", "updated_at"])
                negative_words.replace_negatives(business, negatives)
                selection = group_selection(clusters, settings)
                for c in clusters:
                    c.is_selected = c.name in selection.selected
                business.clusters.bulk_update(clusters, ["is_selected"])
            queue_ads(business)
            return redirect("business_detail", pk=pk)
    return render(
        request,
        "businesses/params.html",
        {
            "business": business,
            "settings": settings,
            "errors": errors,
            "wizard_step": 2,
            "goal_choices": ad_settings.goal_choices(metrika, business.site_url),
            "start_label": date.fromisoformat(settings["start"]).strftime("%d.%m.%Y"),
            "goal_key": f"{settings['goal']['counter_id']}:{settings['goal']['goal_id']}"
            if settings.get("goal")
            else "",
            "negatives": negative_words.negatives_text(business),
            "negative_groups": negative_words.negative_groups(business),
            "why": ad_settings.why(settings, _profile_data(business)),
            **_groups_context(business, clusters, settings),
        },
    )


@login_required
@require_POST
def business_params_groups(request, pk: int):
    """HTMX: re-run the budget selection for the typed budget and period, without saving anything."""
    business = _own(request, pk)
    metrika = business.ad_account.metrika if business.ad_account else []
    clusters = list(business.clusters.order_by("-priority"))
    settings, _ = ad_settings.parse(
        request.POST,
        with_region(request.POST, business.ad_settings),
        metrika,
        {c.pk: c.name for c in clusters},
        timezone.localdate(),
    )
    return render(
        request, "businesses/_groups.html", {"business": business, **_groups_context(business, clusters, settings)}
    )


@login_required
def business_preview(request, pk: int):
    """«Проверка и запуск»: the plan in plain words and every ad as it will look in search; texts are editable."""
    business = _own(request, pk)
    if business.stage != Business.Stage.PREVIEW:
        return redirect("business_detail", pk=pk)
    drafts = list(
        AdDraft.objects.filter(cluster__business=business, cluster__is_selected=True)
        .select_related("cluster")
        .order_by("-cluster__priority")
    )
    errors: dict[str, str] = {}
    if request.method == "POST":
        errors = _save_preview(request.POST, business, drafts)
        if not errors:
            return redirect("business_preview", pk=pk)
    current = plan.build(business)
    return render(
        request,
        "businesses/preview.html",
        {
            "business": business,
            "plan": current,
            "summary": plan.summary(current),
            "drafts": drafts,
            "errors": errors,
            "limits": {"title": ads.TITLE_MAX, "text": ads.TEXT_MAX, "callout": ads.CALLOUT_MAX},
            "advertiser": business.ad_settings.get("advertiser"),
            "advertiser_types": marking.TYPES,
            "wizard_step": 3,
            "quick": business.mode == Business.Mode.AUTO,
            "site": wizard.Card(business, "", "", "", None).site,
            "results": [(k, title) for k, (title, _) in RESULTS.items()],
        },
    )


@login_required
@require_POST
def business_quick(request, pk: int):
    """Quick mode, last screen: region, budget, period and result; groups are re-picked among the written ads."""
    business = _own(request, pk)
    if business.stage != Business.Stage.PREVIEW:
        return redirect("business_detail", pk=pk)
    settings = dict(with_region(request.POST, business.ad_settings))
    options = {str(r["id"]): r for r in settings.get("region_options", [])}
    if request.POST.get("region") in options:
        settings["regions"] = [options[request.POST["region"]]]
    try:
        budget = Decimal(request.POST.get("budget", "").replace(" ", ""))
        end = date.fromisoformat(request.POST.get("end", ""))
    except (InvalidOperation, ValueError):
        messages.error(request, "Проверьте сумму и дату.")
        return redirect("business_preview", pk=pk)
    start = date.fromisoformat(settings["start"])
    period = (end - start).days + 1
    minimum = max(ad_settings.MIN_PERIOD_BUDGET, ad_settings.MIN_DAILY_BUDGET * period)
    if not ad_settings.MIN_DAYS <= period <= ad_settings.MAX_DAYS or budget < minimum:
        messages.error(
            request, f"Минимальный бюджет на этот срок — {minimum:.0f} ₽, срок — до {ad_settings.MAX_DAYS} дней."
        )
        return redirect("business_preview", pk=pk)
    settings.update(budget=str(budget.quantize(Decimal(1))), end=end.isoformat())
    result = request.POST.get("result")
    if result in RESULTS and result != business.brief.get("result"):
        actions = RESULTS[result][1]
        metrika = business.ad_account.metrika if business.ad_account else []
        settings["goal"] = ad_settings.pick_goal(metrika, business.site_url, actions) if actions else None
        business.brief = {**business.brief, "result": result}
    written = business.clusters.filter(ad_drafts__is_enabled=True).exclude(keywords=[]).distinct()
    with transaction.atomic():
        business.ad_settings = settings
        business.save(update_fields=["ad_settings", "brief", "updated_at"])
        negative_words.select_groups(business, settings, at_least_one=True, among=written.order_by("-priority"))
    return redirect("business_preview", pk=pk)


def _save_preview(post, business: Business, drafts: list[AdDraft]) -> dict[str, str]:
    """Owner's edits; the same moderation rules as for generated copy, except prices (the owner knows them)."""
    errors = {}
    for draft in drafts:
        for kind, limit in (("titles", ads.TITLE_MAX), ("texts", ads.TEXT_MAX)):
            lines = [ads.clean(v) for v in post.getlist(f"ad-{draft.pk}-{kind}") if ads.clean(v)]
            for line in lines:
                problem = ads.owner_violation(line, limit)
                if problem:
                    errors[f"{draft.pk}-{kind}"] = f"«{line}»: {problem}"
            if lines:
                setattr(draft, kind, lines)
        draft.edited_by_user = True
    if errors:
        return errors
    AdDraft.objects.bulk_update(drafts, ["titles", "texts", "edited_by_user"])
    settings = dict(business.ad_settings)
    settings["callouts"] = [c for c in (ads.clean(v) for v in post.getlist("callout")) if c][:4]
    kept = set(post.getlist("photo"))
    settings["photos"] = [p for p in settings.get("photos", []) if p["url"] in kept]
    business.ad_settings = settings
    business.save(update_fields=["ad_settings", "updated_at"])
    return {}


def _groups_context(business, clusters, settings) -> dict:
    selection = group_selection(clusters, settings)
    scale = Decimal(ad_settings.days(settings)) / Decimal(30)
    rows = []
    for c in clusters:
        rows.append(
            {
                "cluster": c,
                "selected": c.name in selection.selected,
                "reason": selection.reserve.get(c.name, ""),
                "excluded": c.name in settings.get("excluded_groups", []),
                "clicks": round(int(c.forecast["clicks"]) * scale),
                "need": (Decimal(c.forecast["budget"]) * scale).quantize(Decimal(1)),
                "examples": list(c.queries.order_by("-frequency").values_list("phrase", "frequency")[:12]),
            }
        )
    rows.sort(key=lambda r: (not r["selected"], -r["clicks"]))
    return {
        "groups": rows,
        "recommended": semantics.round_budget(selection.recommended),
        "days": ad_settings.days(settings),
    }


@login_required
@require_POST
def business_advertiser(request, pk: int):
    """Advertiser data for marking; validated here, sent to Direct by the worker."""
    business = _own(request, pk)
    advertiser, errors = marking.validate(
        request.POST.get("kind", ""), request.POST.get("inn", ""), request.POST.get("name", "")
    )
    if errors:
        for error in errors:
            messages.error(request, error)
    else:
        set_advertiser.defer(business_id=business.pk, kind=advertiser.kind, inn=advertiser.inn, name=advertiser.name)
        messages.info(request, "Передаём данные в Директ.")
    return redirect("business_preview", pk=pk)


@login_required
def business_tracking(request, pk: int):
    """«Счётчик Метрики»: create a counter and goals if needed, show the code and how to install it."""
    business = _own(request, pk)
    if request.method == "POST":
        setup_tracking.defer(business_id=business.pk)
        return redirect("business_tracking", pk=pk)
    metrika = business.ad_account.metrika if business.ad_account else []
    counter = next(iter(ad_settings.site_counters(metrika, business.site_url)), None)
    runs = latest_runs(business, ["tracking"])
    run = runs["tracking"]
    context = {
        "business": business,
        "counter": counter,
        "run": run,
        "busy": bool(run and run.status in (StepRun.Status.RUNNING, StepRun.Status.QUEUED)),
        "code": (business.ad_settings.get("tracking") or {}).get("code", ""),
        "goals": counter["goals"] if counter else [],
        "back": request.GET.get("back", ""),
    }
    template = "businesses/_tracking.html" if request.htmx else "businesses/tracking.html"
    return render(request, template, context)


@login_required
def region_search(request):
    """HTMX: cities and regions of Russia by name; with an empty query — the suggestions for this business."""
    query = request.GET.get("region_q", "").strip()
    options = [
        {"id": int(i), "name": n}
        for i, _, n in (o.partition(":") for o in request.GET.get("options", "").split("|"))
        if i.isdigit()
    ]
    dictionary = geo.dictionary()
    found = geo.search(query, dictionary) if query and dictionary else []
    if not query or (query and not dictionary):
        found = [r for r in options if query.lower() in r["name"].lower()] if query else options
    return render(request, "_region_list.html", {"found": found, "query": query})


def with_region(post, settings: dict) -> dict:
    """Settings whose options include the region picked by search, so the form parser accepts it."""
    region_id = post.get("region", "")
    known = {str(r["id"]) for r in settings.get("region_options", [])}
    if not region_id.isdigit() or region_id in known:
        return settings
    dictionary = geo.dictionary() or []
    region = geo.find(int(region_id), dictionary)
    if region is None:
        return settings
    name = post.get("region_name") or region.name  # the label with its region, as the owner saw it
    return {**settings, "region_options": [*settings.get("region_options", []), {"id": region.id, "name": name}]}


def _profile_data(business: Business) -> dict:
    profile = business.profiles.first()
    return profile.data if profile else {}


def _account_initial(request) -> dict:
    account = current_account(request)
    return {"ad_account": account} if account else {}


def _own(request, pk: int) -> Business:
    return get_object_or_404(Business, pk=pk, user=request.user)


def _progress_context(business: Business) -> dict:
    runs = latest_runs(business, RUNNING_STAGES.get(business.stage, RESEARCH_STEPS))
    failed_run = next((run for run in runs.values() if run and run.status == StepRun.Status.FAILED), None)
    failed = failed_run is not None
    now = timezone.now()
    steps = [(STEP_TITLES[name], run, progress(run, now)) for name, run in runs.items()]
    return {
        "business": business,
        "steps": steps,
        "overall": sum(p for _, _, p in steps) // len(steps) if steps else 0,
        "failed": failed,
        "error": failed_run.error if failed_run else "",
        "wizard_step": {Business.Stage.SEMANTICS: 2, Business.Stage.ADS: 3, Business.Stage.CREATING: 3}.get(
            business.stage, 1
        ),
        **_ad_cards(business),
    }


AD_CARDS = 6


def _ad_cards(business: Business) -> dict:
    """What the waiting screen already knows about the future ads: blanks, then the services, then written ads."""
    blanks = [{"key": f"blank-{i}", "state": "blank"} for i in range(3)]
    if business.stage == Business.Stage.COLLECTING:
        return {"cards": blanks, "cards_more": 0, "cards_ready": 0}
    if business.stage == Business.Stage.SEMANTICS:
        profile = business.profiles.first()
        names = [s["name"] for s in (profile.data.get("services") or [])] if profile else []
        cards = [{"key": f"s-{i}", "state": "named", "name": n} for i, n in enumerate(names[:AD_CARDS])]
        return {"site": "", "cards": cards or blanks, "cards_more": max(0, len(names) - AD_CARDS), "cards_ready": 0}
    clusters = (
        business.clusters.filter(is_selected=True)
        .annotate(n_queries=Count("queries"))
        .order_by("-priority")
        .prefetch_related("ad_drafts")
    )
    cards = []
    for cluster in clusters:
        draft = next((d for d in cluster.ad_drafts.all() if d.is_enabled), None)
        card = {"key": f"c-{cluster.pk}", "state": "ready" if draft else "named", "name": cluster.name}
        card["queries"] = cluster.n_queries
        if draft:
            card["title"], card["text"] = (draft.titles or [""])[0], (draft.texts or [""])[0]
        cards.append(card)
    return {
        "site": business.site_url.removeprefix("https://").removeprefix("http://").removeprefix("www.").rstrip("/"),
        "cards": cards[:AD_CARDS] or blanks,
        "cards_more": max(0, len(cards) - AD_CARDS),
        "cards_ready": sum(c["state"] == "ready" for c in cards),
        "cards_total": len(cards),
    }
