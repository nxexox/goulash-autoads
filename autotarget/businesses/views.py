"""Wizard screens. Work happens in the worker; views only read state and enqueue steps (no external calls here)."""

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from autotarget.pipeline.runner import latest_runs

from .forms import SiteForm
from .models import Business, Profile, StepRun
from .profile_form import ProfileEditor
from .tasks import RESEARCH_STEPS, queue_research

STEP_TITLES = {"collect": "Изучаем сайт и ищем отзывы о вас", "profile": "Составляем описание бизнеса"}


@login_required
def business_list(request):
    return render(request, "businesses/list.html", {"businesses": request.user.businesses.order_by("-updated_at")})


@login_required
def business_new(request):
    form = SiteForm(request.POST or None)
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
    if business.stage == Business.Stage.COLLECTING:
        return render(request, "businesses/progress.html", _progress_context(business))
    return render(request, "businesses/next_stage.html", {"business": business, "wizard_step": 2})


@login_required
def business_progress(request, pk: int):
    """HTMX poll: the step list, or a redirect header once the profile is ready."""
    business = _own(request, pk)
    if business.stage != Business.Stage.COLLECTING:
        response = HttpResponse()
        response["HX-Redirect"] = reverse("business_detail", args=[pk])
        return response
    return render(request, "businesses/_progress.html", _progress_context(business))


@login_required
@require_POST
def business_retry(request, pk: int):
    business = _own(request, pk)
    queue_research(business)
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


def _own(request, pk: int) -> Business:
    return get_object_or_404(Business, pk=pk, user=request.user)


def _progress_context(business: Business) -> dict:
    runs = latest_runs(business, RESEARCH_STEPS)
    failed = any(run and run.status == StepRun.Status.FAILED for run in runs.values())
    return {
        "business": business,
        "steps": [(STEP_TITLES[name], run) for name, run in runs.items()],
        "failed": failed,
        "wizard_step": 1,
    }
