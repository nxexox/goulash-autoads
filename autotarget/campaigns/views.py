"""Campaign screen: create from the preview, launch, pause, resume, change the budget, see moderation and the log.

Buttons only queue executor tasks; the screen polls until the task finishes.
"""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from autotarget.businesses import ad_settings, site_views, wizard
from autotarget.businesses.models import Business
from autotarget.businesses.site_views import blocked_services
from autotarget.businesses.views import tracking_context, with_region
from autotarget.core import jobs
from autotarget.pipeline import ads as ad_rules
from autotarget.pipeline import plan as plans
from autotarget.pipeline.runner import latest_runs
from autotarget.semantics import services as negative_words

from . import moderation, regenerate
from .journal import explain
from .models import AdDraft, Plan
from .tasks import queue_action, queue_create
from .tasks import rewrite as rewrite_task

ACTIONS = ["create", "launch", "pause", "resume", "budget", "settings", "ads"]
CAMPAIGN_STATUS = {
    "DRAFT": "Черновик — реклама не показывается, пока вы её не запустите.",
    "MODERATION": "Яндекс проверяет объявления. Обычно это занимает до нескольких часов.",
    "ACCEPTED": "Объявления одобрены.",
    "REJECTED": "Яндекс отклонил объявления — посмотрите причину ниже.",
}
AD_STATUS = {
    "DRAFT": "черновик",
    "MODERATION": "на проверке",
    "PREACCEPTED": "предварительно одобрено",
    "ACCEPTED": "одобрено",
    "REJECTED": "отклонено",
}


@login_required
@require_POST
def create(request, pk: int):
    """Freezes the current plan and asks the executor to build it in Direct (as drafts)."""
    business = _own(request, pk, stages=[Business.Stage.PREVIEW, Business.Stage.CREATING])
    if business.ad_settings.get("simulated"):  # a simulation version: «В Директ» moves it to the real campaign
        return redirect("business_preview", pk=pk)
    if business.stage == Business.Stage.PREVIEW:
        if not business.ad_settings.get("advertiser"):
            messages.error(request, "Сначала укажите данные для маркировки — без них Директ не примет рекламу.")
            return redirect(reverse("business_preview", args=[pk]) + "#advertiser")
        if site_views.waiting(business):
            messages.info(request, "Проверяем сайт — это меньше минуты. Нажмите «Создать» ещё раз, когда закончим.")
            return redirect(reverse("business_preview", args=[pk]) + "#site-check")
        if blocked_services(business):
            messages.error(request, "Страницы некоторых объявлений не открываются — поправьте их в «Сайт и заявки».")
            return redirect(reverse("business_preview", args=[pk]) + "#site-check")
        if business.clusters.filter(is_selected=True, ad_drafts__isnull=True).exists():
            messages.error(request, "Не для всех услуг готовы объявления.")
            return redirect("business_params", pk=pk)
    with transaction.atomic():
        snapshot = plans.build(business)
        version = (business.plans.order_by("-version").values_list("version", flat=True).first() or 0) + 1
        business.plans.filter(status=Plan.Status.DRAFT).update(status=Plan.Status.SUPERSEDED)
        plan = Plan.objects.create(
            business=business,
            version=version,
            snapshot=snapshot,
            summary="\n".join(plans.summary(snapshot)),
            budget_limit=Decimal(snapshot["campaign"]["budget"]),
            period_start=date.fromisoformat(snapshot["campaign"]["start"]),
            period_end=date.fromisoformat(snapshot["campaign"]["end"]),
        )
        business.stage = Business.Stage.CREATING
        business.save(update_fields=["stage", "updated_at"])
    queue_create(business, plan.pk)
    return redirect("business_detail", pk=pk)


ACTION_LABELS = {
    "create": "создание кампании",
    "launch": "запуск рекламы",
    "pause": "пауза",
    "resume": "продолжение показов",
    "budget": "новый бюджет и срок",
    "settings": "новые настройки",
    "ads": "новые тексты объявлений",
}
FRESH_RESULT = timedelta(minutes=30)
WHO = [("all", "Все"), ("system", "Сервис"), ("user", "Вы")]
CAMPAIGN_STAGES = [Business.Stage.CREATED, Business.Stage.LAUNCHED]


def _context(request, business: Business, tab: str) -> dict:
    objects = {o.local_key: o for o in business.platform_objects.filter(kind__in=["campaign", "ad"])}
    state = objects["campaign"].last_state if "campaign" in objects else {}
    runs = latest_runs(business, ACTIONS)
    busy = any(r and r.status == "running" for r in runs.values())
    failed = next(
        (
            r
            for r in runs.values()
            if r and r.status == "failed" and r.finished_at and r.finished_at >= business.updated_at
        ),
        None,
    )
    current_plan = business.plans.filter(status__in=["created", "launched"]).first()
    groups = [
        {
            "name": g["name"],
            "state": objects.get(f"{g['key']}:ad").last_state if objects.get(f"{g['key']}:ad") else {},
        }
        for g in (current_plan.snapshot["groups"] if current_plan else [])
    ]
    settings_ = business.ad_settings
    photos = [p["url"] for p in settings_.get("photos", [])] if settings_.get("placements", {}).get("network") else []
    ads = _ads(business)
    for i, ad in enumerate(ads):
        ad["label"] = AD_STATUS.get(ad["state"].get("Status"), "—")
        ad["photo"] = photos[i % len(photos)] if photos else ""
    context = {
        "business": business,
        "tab": tab,
        "state": state,
        "campaign_id": objects["campaign"].platform_id if "campaign" in objects else "",
        "status_text": status_text(state),
        "paused": state.get("State") == "SUSPENDED",
        "groups": [{**g, "label": AD_STATUS.get(g["state"].get("Status"), "—")} for g in groups],
        "changes": [(c, explain(c)) for c in business.changes.all()[:20]],
        "busy": busy,
        "failed": failed,
        "end_label": date.fromisoformat(settings_["end"]).strftime("%d.%m.%Y"),
        "card": wizard.card(business),
        "days_left": max(0, (date.fromisoformat(settings_["end"]) - date.today()).days + 1),
        "money_days": money_days(business),
        "period_over": period_over(business),
        "wizard_step": 4 if business.stage == Business.Stage.LAUNCHED else 3,
        "ads": ads,
        "network_photos": photos,
        "rejected": moderation.rejected(ads),
        "action": action_result(business),
    }
    last_pause = business.changes.filter(action="pause").first()
    if context["paused"] and last_pause and last_pause.reason_code == "budget_guard":
        context["guard_reason"] = explain(last_pause)
    return context


@login_required
def campaign(request, pk: int):
    business = _own(request, pk, stages=CAMPAIGN_STAGES)
    context = _context(request, business, "overview")
    context["summary"] = plans.summary(plans.build(business))
    context["service_spend"] = business.spends.aggregate(total=Sum("cost"))["total"]
    from autotarget.stats import versions

    context.update(versions.context(business))  # the «Симуляции» block: versions of this campaign
    if not business.ad_settings.get("simulated"):
        context.update(site_views.context(business))  # «Сайт и заявки»
    partial = request.htmx and request.htmx.target == "status"  # the sim banner refreshes the whole <main>
    template = "campaigns/_status.html" if partial else "campaigns/campaign.html"
    return render(request, template, context)


@login_required
def ads_page(request, pk: int):
    business = _own(request, pk, stages=CAMPAIGN_STAGES)
    context = _context(request, business, "ads")
    context["limits"] = {"title": ad_rules.TITLE_MAX, "text": ad_rules.TEXT_MAX}
    return render(request, "campaigns/ads.html", context)


@login_required
def settings_page(request, pk: int):
    business = _own(request, pk, stages=CAMPAIGN_STAGES)
    context = _context(request, business, "settings")
    metrika = business.ad_account.metrika if business.ad_account else []
    settings_ = business.ad_settings
    profile = business.profiles.first()
    context.update(
        settings=settings_,
        goal_choices=ad_settings.goal_groups(metrika, business.site_url),
        goal_key=f"{settings_['goal']['counter_id']}:{settings_['goal']['goal_id']}" if settings_.get("goal") else "",
        negatives=negative_words.negatives_text(business),
        negative_groups=negative_words.negative_groups(business),
        why=ad_settings.why(settings_, profile.data if profile else {}),
        region_now=ad_settings.chosen_regions(settings_),
        **tracking_context(business),
    )
    return render(request, "campaigns/settings.html", context)


@login_required
def journal_page(request, pk: int):
    """Everything that changed in the campaign, by the owner or by the service; searchable."""
    business = _own(request, pk, stages=CAMPAIGN_STAGES)
    context = _context(request, business, "journal")
    who = request.GET.get("who", "all")
    query = request.GET.get("q", "").strip()
    entries = business.changes.all()
    if who in ("system", "user"):
        entries = entries.filter(actor=who)
    changes = [(c, explain(c)) for c in entries[:500]]
    if query:
        changes = [(c, text) for c, text in changes if query.lower() in text.lower()]
    context.update(changes=changes, who=who, who_choices=WHO, query=query)
    return render(request, "campaigns/journal.html", context)


@login_required
def action_status(request, pk: int):
    """HTMX: what happened to the last command sent to Direct."""
    business = _own(request, pk, stages=CAMPAIGN_STAGES)
    return render(request, "campaigns/_action.html", {"business": business, "action": action_result(business)})


def action_result(business: Business) -> dict | None:
    """Queued → «отправляем», then what Direct accepted (our log entries) and what it reports now; or the error."""
    from procrastinate.contrib.django.models import ProcrastinateJob

    pending = (
        ProcrastinateJob.objects.filter(
            task_name__endswith="campaign_action", status__in=["todo", "doing"], args__business_id=business.pk
        )
        .order_by("-id")
        .first()
    )
    if pending:
        return {"state": "run", "label": ACTION_LABELS.get(pending.args.get("action"), "команда")}
    run = business.step_runs.filter(step__in=ACTIONS).exclude(finished_at=None).order_by("-finished_at").first()
    if run is None or timezone.now() - run.finished_at > FRESH_RESULT:
        return None
    result = {"label": ACTION_LABELS.get(run.step, "команда"), "at": run.finished_at, "key": run.pk}
    if run.status == "failed":
        return {**result, "state": "bad", "error": run.error}
    campaign = business.platform_objects.filter(kind="campaign").first()
    result.update(
        state="ok",
        changes=[explain(c) for c in business.changes.filter(created_at__gte=run.started_at, actor="user")[:5]],
        direct=(campaign.last_state.get("StatusClarification", "") if campaign else ""),
    )
    if run.step == "ads":
        result["direct"] = (
            "Объявления отправлены на проверку Яндекса — статус обновится здесь, обычно в течение нескольких часов."
        )
    return result


@login_required
@require_POST
def action(request, pk: int, name: str):
    business = _own(request, pk, stages=[Business.Stage.CREATED, Business.Stage.LAUNCHED])
    if name not in ("launch", "pause", "resume", "budget"):
        return redirect("business_campaign", pk=pk)
    params = {}
    if name == "launch" and (site_views.waiting(business) or blocked_services(business)):
        messages.error(
            request,
            "Проверяем сайт — подождите минуту."
            if site_views.waiting(business)
            else "Страницы некоторых объявлений не открываются — смотрите «Сайт и заявки».",
        )
        return redirect(reverse("business_campaign", args=[pk]) + "#site-check")
    if name == "budget":
        try:
            budget = Decimal(request.POST.get("budget", "").replace(" ", ""))
            end = date.fromisoformat(request.POST.get("end", business.ad_settings["end"]))
        except (InvalidOperation, ValueError):
            messages.error(request, "Проверьте сумму и дату.")
            return redirect("business_campaign", pk=pk)
        start = date.today() if period_over(business) else date.fromisoformat(business.ad_settings["start"])
        days = (end - start).days + 1
        minimum = max(ad_settings.MIN_PERIOD_BUDGET, ad_settings.MIN_DAILY_BUDGET * days)
        if budget < minimum or not ad_settings.MIN_DAYS <= days <= ad_settings.MAX_DAYS:
            messages.error(
                request, f"Минимальный бюджет на этот срок — {minimum:.0f} ₽, срок — до {ad_settings.MAX_DAYS} дней."
            )
            return redirect("business_campaign", pk=pk)
        params = {"budget": str(budget.quantize(Decimal(1))), "end": end.isoformat()}
        if period_over(business):  # renewal: a new period starting today
            params["start"] = date.today().isoformat()
    queue_action(business, name, **params)
    return redirect("business_campaign", pk=pk)


@login_required
@require_POST
def save_settings(request, pk: int):
    """Region, placements, schedule, goal and negative words after creation — applied in Direct by the worker."""
    business = _own(request, pk, stages=[Business.Stage.CREATED, Business.Stage.LAUNCHED])
    if business.ad_settings.get("simulated"):  # a finished simulation is a record: a new version changes things
        return redirect("business_campaign", pk=pk)
    metrika = business.ad_account.metrika if business.ad_account else []
    post = request.POST.copy()
    post.update(
        {"budget": business.ad_settings["budget"], "end": business.ad_settings["end"]}
    )  # budget has its own form
    keep_start = date.fromisoformat(business.ad_settings["start"]) - timedelta(days=1)  # parse never moves it back
    new, errors = ad_settings.parse(post, with_region(post, business.ad_settings), metrika, {}, keep_start)
    new["excluded_groups"] = business.ad_settings.get("excluded_groups", [])
    new["included_groups"] = business.ad_settings.get("included_groups", [])
    if errors:
        for error in errors:
            messages.error(request, error)
        return redirect("business_settings", pk=pk)
    queue_action(business, "settings", new=new, negatives=negative_words.parse_lines(request.POST.get("negatives", "")))
    return redirect("business_settings", pk=pk)


@login_required
@require_POST
def save_ads(request, pk: int):
    """New ad texts; checked by the same rules as before creation, then sent to Direct and to moderation."""
    business = _own(request, pk, stages=[Business.Stage.CREATED, Business.Stage.LAUNCHED])
    if business.ad_settings.get("simulated"):  # a finished simulation is a record: a new version changes things
        return redirect("business_campaign", pk=pk)
    changes, problems = {}, []
    for item in _ads(business):
        titles = [ad_rules.clean(v) for v in request.POST.getlist(f"ad-{item['ad_id']}-titles") if ad_rules.clean(v)]
        texts = [ad_rules.clean(v) for v in request.POST.getlist(f"ad-{item['ad_id']}-texts") if ad_rules.clean(v)]
        for line, limit in [(t, ad_rules.TITLE_MAX) for t in titles] + [(t, ad_rules.TEXT_MAX) for t in texts]:
            if problem := ad_rules.owner_violation(line, limit):
                problems.append(f"«{line}»: {problem}")
        if titles and texts and (titles != item["titles"] or texts != item["texts"]):
            changes[str(item["ad_id"])] = {"titles": titles, "texts": texts}
    if problems:
        for problem in problems:
            messages.error(request, problem)
    elif changes:
        queue_action(business, "ads", ads=changes)
    return redirect("business_ads", pk=pk)


def status_text(state: dict) -> str:
    if state.get("Status") == "ACCEPTED" and state.get("State") == "ON":
        return "Объявления одобрены — реклама показывается по вашему расписанию."
    return CAMPAIGN_STATUS.get(state.get("Status"), "")


def period_over(business: Business) -> bool:
    return date.fromisoformat(business.ad_settings["end"]) < date.today()


def _ads(business: Business) -> list[dict]:
    """Ads in Direct with their current copy (from our drafts, which mirror what was sent)."""
    result = []
    for obj in business.platform_objects.filter(kind="ad"):
        cluster_id = int(obj.local_key.split(":")[0].removeprefix("group-"))
        draft = AdDraft.objects.filter(cluster_id=cluster_id).select_related("cluster").first()
        if draft:
            result.append(
                {
                    "ad_id": int(obj.platform_id),
                    "name": draft.cluster.name,
                    "titles": draft.titles,
                    "texts": draft.texts,
                    "state": obj.last_state,
                }
            )
    return result


def _own(request, pk: int, *, stages) -> Business:
    return get_object_or_404(Business, pk=pk, user=request.user, stage__in=stages)


@login_required
@require_POST
def rewrite(request, pk: int, kind: str):
    """«Переписать» by button: an ad (`draft` in the form), the sitelinks and callouts or new pictures for a group
    (`group`) run in the background (the block is greyed out until done); the profile is collected and built again."""
    business = get_object_or_404(Business, pk=pk, user=request.user)
    if kind not in ("ad", "extras", "profile", "images"):
        return redirect("business_params", pk=pk)
    target, anchor = "", ""
    if kind == "ad":
        draft = get_object_or_404(AdDraft, pk=request.POST.get("draft"), cluster__business=business)
        target, anchor = f"ad:{draft.pk}", f"#ad-{draft.pk}"
    elif kind == "extras":
        target, anchor = "extras", "#extras"
    elif kind == "images":
        cluster = get_object_or_404(business.clusters, pk=request.POST.get("group"))
        target, anchor = f"images:{cluster.pk}", "#photos"
    regen = regenerate.start(business, kind, target)
    if regen is None:
        if not regenerate.left(business):
            messages.warning(request, "Лимит переписываний исчерпан — он обновится в течение суток.")
        return redirect(reverse("business_profile" if kind == "profile" else "business_params", args=[pk]) + anchor)
    if kind == "profile":
        from autotarget.businesses.tasks import queue_research  # noqa: PLC0415

        business.stage = Business.Stage.COLLECTING
        business.save(update_fields=["stage", "updated_at"])
        queue_research(business)
        return redirect("business_detail", pk=pk)
    if kind == "images":  # the owner's wish: a short «what to show», checked by the LLM before drawing
        regen.note = " ".join(request.POST.get("wish", "").split())[:150]
        regen.save(update_fields=["note"])
    jobs.defer(rewrite_task, business.pk, regeneration_id=regen.pk)
    return redirect(reverse("business_params", args=[pk]) + anchor)


@login_required
def rewrite_status(request, pk: int):
    """HTMX poll from a screen with greyed-out blocks: nothing while they are rewritten, then reload the page."""
    business = get_object_or_404(Business, pk=pk, user=request.user)
    response = HttpResponse(status=204)
    if not regenerate.running(business):
        response = HttpResponse()
        response["HX-Refresh"] = "true"
    return response


def money_days(business: Business) -> int | None:
    """Days the money on the Direct account lasts at the campaign's daily share of its budget (None: unknown)."""
    account, settings_ = business.ad_account, business.ad_settings
    if account is None or account.balance is None or not settings_.get("budget"):
        return None
    daily = Decimal(settings_["budget"]) / max(ad_settings.days(settings_), 1)
    return int(account.balance / daily) if daily > 0 else None
