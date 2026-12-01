"""«Войти через Яндекс»: one OAuth consent signs the user in and connects their Direct + Metrika account."""

import logging
import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from autotarget import clients
from autotarget.core.http import ApiError

from . import services, tasks

log = logging.getLogger(__name__)
SESSION_STATE = "yandex_oauth_state"
SESSION_NEXT = "yandex_oauth_next"


def login_page(request):
    if request.user.is_authenticated:
        return redirect("business_list")
    return render(request, "accounts/login.html")


def yandex_start(request):
    """Redirect to Yandex. `?connect=1` from a signed-in user asks for another login to add as an ad account."""
    state = secrets.token_urlsafe(24)
    request.session[SESSION_STATE] = state
    next_url = request.GET.get("next", "")
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        request.session[SESSION_NEXT] = next_url
    connect = request.user.is_authenticated and request.GET.get("connect") == "1"
    return redirect(clients.oauth_client().authorize_url(_redirect_uri(), state, force_confirm=connect))


def yandex_callback(request):
    expected = request.session.pop(SESSION_STATE, None)
    if not expected or not secrets.compare_digest(expected, request.GET.get("state", "")):
        messages.error(request, "Сессия входа устарела. Попробуйте ещё раз.")
        return redirect("login")
    if request.GET.get("error"):
        messages.warning(request, "Вы не дали доступ. Без него мы не сможем запустить рекламу в вашем кабинете.")
        return redirect("login")
    try:
        oauth = clients.oauth_client()
        tokens = oauth.exchange_code(request.GET.get("code", ""))
        yandex_user = oauth.user_info(tokens.access_token)
    except ApiError:
        log.exception("Yandex OAuth failed")
        messages.error(request, "Яндекс не ответил. Попробуйте войти ещё раз через минуту.")
        return redirect("login")

    current = request.user if request.user.is_authenticated else None
    user, account = services.sign_in(yandex_user, tokens, current_user=current)
    if current is None:
        login(request, user)
    tasks.sync_metrika.defer(ad_account_id=account.pk)
    return redirect(request.session.pop(SESSION_NEXT, "") or "business_list")


@login_required
def ad_accounts(request):
    accounts = request.user.ad_accounts.order_by("connected_at")
    template = "accounts/_ad_accounts.html" if request.htmx else "accounts/ad_accounts.html"
    return render(
        request, template, {"accounts": accounts, "syncing": any(a.metrika_synced_at is None for a in accounts)}
    )


@login_required
def select_account(request, pk: int):
    """Top-bar switcher: 0 shows campaigns of all accounts."""
    if pk and not request.user.ad_accounts.filter(pk=pk).exists():
        return redirect("business_list")
    request.session[services.SESSION_ACCOUNT] = pk or None
    return redirect("business_list")


@login_required
def profile(request):
    """What the service knows about the owner — nothing beyond Yandex login, ID and connected accounts."""
    accounts = request.user.ad_accounts.order_by("connected_at")
    return render(
        request,
        "accounts/profile.html",
        {"accounts": accounts, "campaigns": request.user.businesses.count()},
    )


@require_POST
def logout_view(request):
    logout(request)
    return redirect("login")


def _redirect_uri() -> str:
    return settings.BASE_URL.rstrip("/") + reverse("yandex_callback")


@login_required
@require_POST
def refresh_goals(request, business_pk: int):
    """«Обновить список целей»: Metrika's counters and goals are stored when the account connects; a goal made later
    shows up only after this. Reloads the page (htmx)."""
    from django.http import HttpResponse

    business = request.user.businesses.select_related("ad_account").filter(pk=business_pk).first()
    if business and business.ad_account:
        try:
            tasks.sync_metrika(ad_account_id=business.ad_account.pk)
        except ApiError:
            log.exception("metrika refresh failed for %s", business_pk)
            messages.error(request, "Метрика не ответила. Попробуйте через минуту.")
    return HttpResponse(status=204, headers={"HX-Refresh": "true"})
