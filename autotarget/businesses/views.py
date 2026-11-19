"""Wizard screens. Work happens in the worker; views only read state and enqueue steps (no external calls here)."""

from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render

from .forms import SiteForm
from .models import Business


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
        # enqueueing the collection step arrives with the pipeline
        return redirect("business_detail", pk=business.pk)
    return render(request, "businesses/new.html", {"form": form})


@login_required
def business_detail(request, pk: int):
    business = get_object_or_404(Business, pk=pk, user=request.user)
    return render(request, "businesses/detail.html", {"business": business, "stages": Business.Stage.choices})
