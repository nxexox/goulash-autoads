"""Campaign screen: create from the preview, launch, pause, resume, change the budget, see moderation and the log.

Buttons only queue executor tasks; the screen polls until the task finishes.
"""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from autotarget.businesses import ad_settings, wizard
from autotarget.businesses.models import Business
from autotarget.pipeline import ads as ad_rules
from autotarget.pipeline import plan as plans
from autotarget.pipeline.runner import latest_runs
from autotarget.semantics import services as negative_words

from . import moderation
from .journal import explain
from .models import AdDraft, Plan
from .tasks import queue_action, queue_create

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


@login_required
def campaign(request, pk: int):
    business = _own(request, pk, stages=[Business.Stage.CREATED, Business.Stage.LAUNCHED])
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
    groups = (
        [
            {
                "name": g["name"],
                "state": objects.get(f"{g['key']}:ad").last_state if objects.get(f"{g['key']}:ad") else {},
            }
            for g in business.plans.filter(status__in=["created", "launched"]).first().snapshot["groups"]
        ]
        if business.plans.filter(status__in=["created", "launched"]).exists()
        else []
    )
    context = {
        "business": business,
        "state": state,
        "campaign_id": objects["campaign"].platform_id if "campaign" in objects else "",
        "status_text": status_text(state),
        "paused": state.get("State") == "SUSPENDED",
        "groups": [{**g, "label": AD_STATUS.get(g["state"].get("Status"), "—")} for g in groups],
        "changes": [(c, explain(c)) for c in business.changes.all()[:20]],
        "busy": busy,
        "failed": failed,
        "end_label": date.fromisoformat(business.ad_settings["end"]).strftime("%d.%m.%Y"),
        "card": wizard.card(business),
        "days_left": max(0, (date.fromisoformat(business.ad_settings["end"]) - date.today()).days + 1),
        "period_over": period_over(business),
        "wizard_step": 4 if business.stage == Business.Stage.LAUNCHED else 3,
    }
    metrika = business.ad_account.metrika if business.ad_account else []
    settings_ = business.ad_settings
    context.update(
        settings=settings_,
        goal_choices=ad_settings.goal_choices(metrika, business.site_url),
        goal_key=f"{settings_['goal']['counter_id']}:{settings_['goal']['goal_id']}" if settings_.get("goal") else "",
        negatives=negative_words.negatives_text(business),
        ads=(ads := _ads(business)),
        rejected=moderation.rejected(ads),
        summary=plans.summary(plans.build(business)),
        limits={"title": ad_rules.TITLE_MAX, "text": ad_rules.TEXT_MAX},
    )
    last_pause = business.changes.filter(action="pause").first()
    if context["paused"] and last_pause and last_pause.reason_code == "budget_guard":
        context["guard_reason"] = explain(last_pause)
    template = "campaigns/_status.html" if request.htmx else "campaigns/campaign.html"
    return render(request, template, context)


@login_required
@require_POST
def action(request, pk: int, name: str):
    business = _own(request, pk, stages=[Business.Stage.CREATED, Business.Stage.LAUNCHED])
    if name not in ("launch", "pause", "resume", "budget"):
        return redirect("business_campaign", pk=pk)
    params = {}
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
    metrika = business.ad_account.metrika if business.ad_account else []
    post = request.POST.copy()
    post.update(
        {"budget": business.ad_settings["budget"], "end": business.ad_settings["end"]}
    )  # budget has its own form
    keep_start = date.fromisoformat(business.ad_settings["start"]) - timedelta(days=1)  # parse never moves it back
    new, errors = ad_settings.parse(post, business.ad_settings, metrika, {}, keep_start)
    new["excluded_groups"] = business.ad_settings.get("excluded_groups", [])
    if errors:
        for error in errors:
            messages.error(request, error)
        return redirect("business_campaign", pk=pk)
    queue_action(business, "settings", new=new, negatives=negative_words.parse_lines(request.POST.get("negatives", "")))
    messages.info(request, "Применяем изменения в Директе.")
    return redirect("business_campaign", pk=pk)


@login_required
@require_POST
def save_ads(request, pk: int):
    """New ad texts; checked by the same rules as before creation, then sent to Direct and to moderation."""
    business = _own(request, pk, stages=[Business.Stage.CREATED, Business.Stage.LAUNCHED])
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
        messages.info(request, "Отправляем новые тексты в Директ — после этого Яндекс проверит их заново.")
    return redirect("business_campaign", pk=pk)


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
