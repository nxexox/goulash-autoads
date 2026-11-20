"""«Результаты»: money spent, clicks, requests (Metrika goal) and their cost — from Direct reports as is;
confirmed sales are entered by the owner and kept apart, so requests are never shown as purchases."""

from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from autotarget.businesses.ad_settings import goal_label
from autotarget.businesses.models import Business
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
        },
    )


@login_required
@require_POST
def refresh(request, pk: int):
    business = get_object_or_404(Business, pk=pk, user=request.user, stage=Business.Stage.LAUNCHED)
    sync_one.defer(business_id=business.pk)
    messages.info(request, "Запросили свежие данные у Директа — обновите страницу через минуту.")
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


def _ratio(cost: Decimal, count: int) -> Decimal | None:
    return (cost / count).quantize(Decimal(1)) if count else None
