"""«Результаты»: money spent, clicks, requests (Metrika goal) and their cost — from Direct reports as is;
confirmed sales are entered by the owner and kept apart, so requests are never shown as purchases."""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Max, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from autotarget.businesses.ad_settings import goal_label
from autotarget.businesses.models import Business
from autotarget.campaigns.models import PlatformObject
from autotarget.core import jobs
from autotarget.core.models import Spend
from autotarget.engine import guard

from .models import Sale
from .tasks import sync_one

STAGES = [Business.Stage.CREATED, Business.Stage.LAUNCHED]


@login_required
def results(request, pk: int):
    business = get_object_or_404(Business, pk=pk, user=request.user, stage__in=STAGES)
    goal = business.ad_settings.get("goal")
    if goal:
        goal = {**goal, "name": goal_label(goal["name"])}
    start, end = date.fromisoformat(business.ad_settings["start"]), date.fromisoformat(business.ad_settings["end"])
    all_time = business.stats.aggregate(cost=Sum("cost"), clicks=Sum("clicks"))
    rows = list(business.stats.filter(date__gte=start, date__lte=end).order_by("-date"))  # the current period
    days: dict[date, dict] = {}
    for r in rows:
        day = days.setdefault(
            r.date,
            {"date": r.date, "impressions": 0, "clicks": 0, "cost": Decimal(0), "requests": 0, "partial": r.is_partial},
        )
        day["impressions"] += r.impressions
        day["clicks"] += r.clicks
        day["cost"] += r.cost
        day["requests"] += sum(r.conversions.values())
    totals = {k: sum(d[k] for d in days.values()) for k in ("impressions", "clicks", "cost", "requests")}
    sales = business.sales.order_by("-date")
    sales_count = sales.count()
    sales_amount = sales.aggregate(total=Sum("amount"))["total"] or Decimal(0)
    top = max((d["cost"] for d in days.values()), default=0)
    chart = [
        {**d, "height": int(d["cost"] * 100 / top) if top else 0}
        for d in sorted(days.values(), key=lambda d: d["date"])
    ]
    verdict = guard.check(business) if business.ad_settings.get("budget") else None
    extra = _insights(business, rows, days, totals, start, end, sales_count)
    return render(
        request,
        "stats/results.html",
        {
            "business": business,
            "goal": goal,
            "days": list(days.values()),
            "chart": chart,
            "totals": totals,
            "cpc": _ratio(totals["cost"], totals["clicks"]),
            "cost_per_request": _ratio(totals["cost"], totals["requests"]),
            "sales": sales[:20],
            "sales_count": sales_count,
            "sales_amount": sales_amount,
            "cost_per_client": _ratio(totals["cost"], sales_count),
            "verdict": verdict,
            "wizard_step": 4,
            "synced_at": max((r.date for r in rows), default=None),
            "period": (start, end),
            "all_time": all_time,
            **extra,
        },
    )


@login_required
@require_POST
def refresh(request, pk: int):
    business = get_object_or_404(Business, pk=pk, user=request.user, stage=Business.Stage.LAUNCHED)
    jobs.defer(sync_one, business.pk, "", business_id=business.pk)
    return redirect("business_results", pk=pk)


@login_required
@require_POST
def add_sale(request, pk: int):
    business = get_object_or_404(Business, pk=pk, user=request.user, stage__in=STAGES)
    try:
        day = date.fromisoformat(request.POST.get("date", ""))
        amount = Decimal(request.POST["amount"].replace(" ", "")) if request.POST.get("amount") else None
    except (ValueError, InvalidOperation):
        messages.error(request, "Проверьте дату и сумму продажи.")
        return redirect("business_results", pk=pk)
    Sale.objects.create(business=business, date=day, amount=amount, note=request.POST.get("note", "")[:255])
    return redirect("business_results", pk=pk)


def _insights(business, rows, days, totals, start, end, sales_count) -> dict:
    """What makes the results page readable at a glance: the daily chart data, the budget pace, the funnel, spend by
    service and by placement. Everything from the same Direct rows as the totals."""
    import json

    from autotarget.semantics.models import Cluster

    chart_data = [
        {
            "d": d["date"].strftime("%d.%m"),
            "cost": float(d["cost"]),
            "clicks": d["clicks"],
            "impressions": d["impressions"],
            "requests": d["requests"],
            "partial": d["partial"],
        }
        for d in sorted(days.values(), key=lambda d: d["date"])
    ]
    budget = Decimal(business.ad_settings.get("budget") or 0)
    total_days = max((end - start).days + 1, 1)
    today = min(max(date.today(), start), end)
    elapsed = (today - start).days + 1
    planned = budget * elapsed / total_days
    pace = {
        "budget": budget,
        "spent": totals["cost"],
        "planned": planned.quantize(Decimal(1)),
        "spent_pct": min(int(totals["cost"] * 100 / budget), 100) if budget else 0,
        "planned_pct": min(int(planned * 100 / budget), 100) if budget else 0,
        "day": elapsed,
        "days": total_days,
        "ahead": totals["cost"] > planned * Decimal("1.15"),
        "behind": totals["cost"] < planned * Decimal("0.5") and elapsed > 1,
    }
    funnel = [
        {"name": "Показы", "value": totals["impressions"], "rate": None},
        {
            "name": "Переходы",
            "value": totals["clicks"],
            "rate": _pct(totals["clicks"], totals["impressions"]),
            "rate_name": "CTR",
        },
        {
            "name": "Заявки",
            "value": totals["requests"],
            "rate": _pct(totals["requests"], totals["clicks"]),
            "rate_name": "из переходов",
        },
        {
            "name": "Клиенты",
            "value": sales_count,
            "rate": _pct(sales_count, totals["requests"]),
            "rate_name": "из заявок",
        },
    ]
    names = {}
    for key, platform_id in business.platform_objects.filter(kind="ad_group").values_list("local_key", "platform_id"):
        cluster_id = key.split(":")[0].removeprefix("group-")
        if cluster_id.isdigit():
            names[int(platform_id)] = cluster_id
    clusters = dict(Cluster.objects.filter(pk__in=[int(c) for c in names.values()]).values_list("pk", "name"))
    groups: dict = {}
    for r in rows:
        if r.ad_group_id is None:
            continue
        g = groups.setdefault(r.ad_group_id, {"cost": Decimal(0), "clicks": 0, "requests": 0})
        g["cost"] += r.cost
        g["clicks"] += r.clicks
        g["requests"] += sum(r.conversions.values())
    top = max((g["cost"] for g in groups.values()), default=Decimal(0))
    by_group = sorted(
        (
            {
                "name": clusters.get(int(names.get(gid, 0) or 0), f"Группа {gid}"),
                **g,
                "cpc": _ratio(g["cost"], g["clicks"]),
                "bar": int(g["cost"] * 100 / top) if top else 0,
            }
            for gid, g in groups.items()
        ),
        key=lambda g: -g["cost"],
    )
    net = {"SEARCH": Decimal(0), "AD_NETWORK": Decimal(0)}
    for r in rows:
        if r.network_type in net:
            net[r.network_type] += r.cost
    net_total = sum(net.values())
    by_network = (
        [
            {
                "name": "Поиск Яндекса",
                "key": "sw-search",
                "cost": net["SEARCH"],
                "pct": int(net["SEARCH"] * 100 / net_total),
            },
            {
                "name": "Сайты и приложения",
                "key": "sw-network",
                "cost": net["AD_NETWORK"],
                "pct": 100 - int(net["SEARCH"] * 100 / net_total),
            },
        ]
        if net_total
        else []
    )
    return {
        "chart_json": json.dumps(chart_data),
        "chart_metrics": [
            ("cost", "Расход"),
            ("clicks", "Переходы"),
            ("requests", "Заявки"),
            ("cpc", "Цена перехода"),
        ],
        "pace": pace,
        "funnel": funnel,
        "by_group": by_group,
        "by_network": by_network,
    }


def _pct(part, whole) -> str | None:
    return f"{part * 100 / whole:.1f}%".replace(".", ",") if whole else None


def _ratio(cost: Decimal, count: int) -> Decimal | None:
    return (cost / count).quantize(Decimal(1)) if count else None


STEP_NAMES = {
    "research": "Изучение сайта и профиль",
    "semantics": "Подбор запросов и групп",
    "ads": "Генерация объявлений",
    "images": "Картинки при подготовке",
    "rewrite": "Переписать по кнопке",
    "redraw": "Картинки по кнопке",
    "daily": "Ежедневная оптимизация",
}
# what the owner asks about: preparing the campaign, rewrites by button, keeping it optimised
WORK = {
    "prepare": ("Подготовка кампании", ("research", "semantics", "ads", "images")),
    "redo": ("Перегенерации", ("rewrite", "redraw")),
    "optimise": ("Оптимизация", ("daily",)),
}
PAGE_SIZES = (10, 20, 50, 100)


def _stage_sums(rows) -> dict:
    sums = {key: rows.filter(step__in=steps).aggregate(c=Sum("cost"))["c"] or 0 for key, (_, steps) in WORK.items()}
    return [{"key": k, "name": WORK[k][0], "cost": v} for k, v in sums.items()]


def _json_attr(value) -> str:
    """JSON for an Alpine x-data attribute: escaped, so a business name cannot break out of it."""
    import json

    from django.utils.html import escape

    return escape(json.dumps(value, ensure_ascii=False))


@login_required
def spend(request):
    """What AI Studio calls cost, filtered: per campaign, per kind of work, per run of a step, per call. The owner
    sees their own; later this page goes to administrators only."""
    from datetime import datetime

    from django.core.paginator import Paginator
    from django.db.models import Min, Q

    get = request.GET
    rows = Spend.objects.filter(user=request.user)
    businesses = list(request.user.businesses.order_by("name").values("pk", "name", "site_url"))
    business = None
    if get.get("business", "").isdigit():
        business = request.user.businesses.filter(pk=int(get["business"])).first()
        rows = rows.filter(business=business) if business else rows.none()
    if get.get("stage") in WORK:
        rows = rows.filter(step__in=WORK[get["stage"]][1])
    if get.get("step") in STEP_NAMES:
        rows = rows.filter(step=get["step"])
    if get.get("kind") in Spend.Kind.values:
        rows = rows.filter(kind=get["kind"])
    for field, lookup in (("from", "created_at__date__gte"), ("to", "created_at__date__lte")):
        try:
            rows = rows.filter(**{lookup: datetime.strptime(get.get(field, ""), "%Y-%m-%d").date()})
        except ValueError:
            pass
    query = get.get("q", "").strip()[:100]
    if query:
        rows = rows.filter(Q(business_name__icontains=query) | Q(model__icontains=query))
    batch = get.get("batch", "")[:32]
    run = None
    if batch:
        rows = rows.filter(batch=batch)
        first = rows.order_by("created_at").first()
        if first:
            run = {"step": STEP_NAMES.get(first.step, first.step), "started": first.created_at}

    per_page = int(get["per"]) if get.get("per", "").isdigit() and int(get["per"]) in PAGE_SIZES else 20
    view = "calls" if batch or get.get("view") == "calls" else "runs"
    if view == "runs":
        listing = (
            rows.values("batch", "business_id", "business_name", "step")
            .annotate(cost=Sum("cost"), calls=Count("id"), started=Min("created_at"), finished=Max("created_at"))
            .order_by("-started")
        )
    else:
        listing = rows.order_by("-created_at")
    page = Paginator(listing, per_page).get_page(get.get("page"))
    pages = page.paginator.get_elided_page_range(page.number, on_each_side=2, on_ends=1)
    for item in page:
        step = item["step"] if view == "runs" else item.step
        name = STEP_NAMES.get(step, step or "—")
        if view == "runs":
            item["step_name"] = name
        else:
            item.step_name = name

    by_business = list(
        rows.values("business_id")  # a business renamed after its profile keeps one row
        .annotate(business_name=Max("business_name"), cost=Sum("cost"), calls=Count("id"))
        .order_by("-cost")[:50]
    )
    campaigns = dict(
        PlatformObject.objects.filter(
            kind=PlatformObject.Kind.CAMPAIGN, business_id__in=[b["business_id"] for b in by_business]
        ).values_list("business_id", "platform_id")
    )
    names = {b["pk"]: b["name"] or b["site_url"] for b in businesses}
    for b in by_business:
        b["business_name"] = names.get(b["business_id"], b["business_name"])  # the current name, if still there
        b["campaign_id"] = campaigns.get(b["business_id"])
        b["stages"] = _stage_sums(rows.filter(business_id=b["business_id"]))

    def keep(*drop: str) -> str:
        params = get.copy()
        for key in ("page", *drop):
            params.pop(key, None)
        return params.urlencode()

    return render(
        request,
        "stats/spend.html",
        {
            "business": business,
            "businesses": businesses,
            "businesses_json": _json_attr([{"pk": b["pk"], "name": b["name"] or b["site_url"]} for b in businesses]),
            "total": rows.aggregate(cost=Sum("cost"), calls=Count("id")),
            "stages": _stage_sums(rows),
            "by_business": by_business,
            "page": page,
            "view": view,
            "batch": batch,
            "run": run,
            "pages": list(pages),
            "ellipsis": page.paginator.ELLIPSIS,
            "filters": get,
            "query_keep": keep("view"),
            "keep_no_batch": keep("batch", "view"),
            "keep_no_per": keep("per"),
            "step_names": STEP_NAMES,
            "stage_names": {k: v[0] for k, v in WORK.items()},
            "kinds": Spend.Kind.choices,
            "page_sizes": PAGE_SIZES,
            "per_page": per_page,
        },
    )


@login_required
def sim_status(request, pk: int):
    """HTMX poll of a running simulation: the banner with its progress."""
    business = get_object_or_404(request.user.businesses, pk=pk)
    return render(request, "stats/_sim_banner.html", {"business": business})


@login_required
@require_POST
def sim_stop(request, pk: int):
    """«Остановить»: the simulator stops at its next virtual hour; what is computed stays."""
    business = get_object_or_404(request.user.businesses, pk=pk)
    business.sim_runs.filter(status="running").update(stop_requested=True)
    return redirect("business_campaign", pk=pk)


@login_required
@require_POST
def simulate(request, pk: int):
    """«Запустить симуляцию»: on a campaign (its settings now, or a quick budget/period), or on a version's draft.
    Each run is a version of the real campaign; no daily limit — it costs nothing, one at a time."""

    from autotarget.stats import versions
    from autotarget.stats.models import SimRun
    from autotarget.stats.tasks import simulate_campaign

    business = get_object_or_404(request.user.businesses, pk=pk)
    if business.ad_settings.get("simulated") and not versions.is_draft(business):
        return redirect("business_campaign", pk=pk)  # a result or a frozen version: «Изменить» makes a draft
    if business.clusters.filter(is_selected=True, ad_drafts__isnull=True).exists():
        messages.error(request, "Не для всех услуг готовы объявления — симуляцию запустим, когда они появятся.")
        return redirect("business_params", pk=pk)
    source = versions.source_of(business)
    if source.sim_sources.filter(status="running").exists():
        messages.info(request, "Симуляция уже идёт.")
        return redirect(_versions_url(source))
    plan = {k: request.POST.get(k, "").strip() for k in ("budget", "start", "end")}
    plan = {k: v for k, v in plan.items() if v}
    parent = SimRun.objects.filter(pk=business.ad_settings.get("sim_parent"), source=source).first()
    base = versions.freeze(business)
    if plan:  # «Прогнать с этим бюджетом и сроком»: the version keeps what it ran with
        base.ad_settings = {**base.ad_settings, **plan}
        base.save(update_fields=["ad_settings"])
    note = versions.note(parent.base if parent and parent.base else source, base)
    if not parent and note == "Без изменений":
        note = "Как в кампании"
    run = SimRun.objects.create(business=source, source=source, base=base, note=note, days=0, result={"plan": plan})
    versions.prune(source)
    simulate_campaign.defer(sim_run_id=run.pk)
    return redirect(_versions_url(source))


def _versions_url(business) -> str:
    return f"{reverse('business_detail', args=[business.pk])}#simulation"


@login_required
@require_POST
def sim_edit(request, run_id: int):
    """«Изменить»: a draft of the version on the usual screens; «Запустить симуляцию» there runs the next one."""
    from autotarget.stats import versions
    from autotarget.stats.models import SimRun

    run = get_object_or_404(SimRun, pk=run_id, source__user=request.user)
    draft = versions.draft_from(run)
    return redirect("business_params", pk=draft.pk)


@login_required
@require_POST
def sim_apply(request, run_id: int):
    """«Запустить в Директе с этими настройками»: the version's settings go to the real campaign; ads start only
    with its own button."""
    from autotarget.stats import versions
    from autotarget.stats.models import SimRun

    run = get_object_or_404(SimRun, pk=run_id, source__user=request.user)
    messages.success(request, versions.apply(run))
    return redirect("business_detail", pk=run.source_id)


@login_required
def simulate_status(request, pk: int):
    business = get_object_or_404(request.user.businesses, pk=pk)
    from autotarget.stats import versions

    return render(request, "stats/_simulate_box.html", {"business": business, **versions.context(business)})
