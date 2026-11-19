"""Wizard screens. Work happens in the worker; views only read state and enqueue steps (no external calls here)."""

from datetime import date
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from autotarget.pipeline import semantics
from autotarget.pipeline.runner import latest_runs
from autotarget.semantics.models import NegativeKeyword
from autotarget.semantics.tasks import SEMANTICS_STEPS, queue_semantics

from . import ad_settings
from .forms import SiteForm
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
}
RUNNING_STAGES = {Business.Stage.COLLECTING: RESEARCH_STEPS, Business.Stage.SEMANTICS: SEMANTICS_STEPS}


@login_required
def business_list(request):
    return render(request, "businesses/list.html", {"businesses": request.user.businesses.order_by("-updated_at")})


@login_required
def business_new(request):
    form = SiteForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        business = form.save(commit=False)
        business.user = request.user
        business.ad_account = request.user.ad_accounts.order_by("connected_at").first()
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
    (queue_semantics if business.stage == Business.Stage.SEMANTICS else queue_research)(business)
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
            request.POST, business.ad_settings, metrika, {c.pk: c.name for c in clusters}, timezone.localdate()
        )
        negatives = _lines(request.POST.get("negatives", ""))
        if not errors:
            with transaction.atomic():
                business.ad_settings = settings
                business.stage = Business.Stage.PREVIEW
                business.save(update_fields=["ad_settings", "stage", "updated_at"])
                _save_negatives(business, negatives)
                selection = _selection(clusters, settings)
                for c in clusters:
                    c.is_selected = c.name in selection.selected
                business.clusters.bulk_update(clusters, ["is_selected"])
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
            "negatives": "\n".join(business.negative_keywords.order_by("phrase").values_list("phrase", flat=True)),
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
        request.POST, business.ad_settings, metrika, {c.pk: c.name for c in clusters}, timezone.localdate()
    )
    return render(
        request, "businesses/_groups.html", {"business": business, **_groups_context(business, clusters, settings)}
    )


def _selection(clusters, settings) -> semantics.Selection:
    forecasts = [
        semantics.GroupForecast(
            **{**c.forecast, "budget": Decimal(c.forecast["budget"]), "budget_max": Decimal(c.forecast["budget_max"])}
        )
        for c in clusters
    ]
    return semantics.select(
        forecasts,
        Decimal(settings["budget"] or 0),
        ad_settings.days(settings),
        set(settings.get("excluded_groups", [])),
    )


def _groups_context(business, clusters, settings) -> dict:
    selection = _selection(clusters, settings)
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


def _save_negatives(business, phrases: list[str]) -> None:
    current = set(business.negative_keywords.values_list("phrase", flat=True))
    business.negative_keywords.exclude(phrase__in=phrases).delete()
    NegativeKeyword.objects.bulk_create(
        [
            NegativeKeyword(business=business, phrase=p, source=NegativeKeyword.Source.USER)
            for p in phrases
            if p not in current
        ]
    )


def _lines(text: str) -> list[str]:
    return list(dict.fromkeys(semantics.normalize(line) for line in text.splitlines() if semantics.normalize(line)))


def _own(request, pk: int) -> Business:
    return get_object_or_404(Business, pk=pk, user=request.user)


def _progress_context(business: Business) -> dict:
    runs = latest_runs(business, RUNNING_STAGES.get(business.stage, RESEARCH_STEPS))
    failed = any(run and run.status == StepRun.Status.FAILED for run in runs.values())
    return {
        "business": business,
        "steps": [(STEP_TITLES[name], run) for name, run in runs.items()],
        "failed": failed,
        "wizard_step": 2 if business.stage == Business.Stage.SEMANTICS else 1,
    }
