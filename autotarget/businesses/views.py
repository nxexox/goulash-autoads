"""Wizard screens. Work happens in the worker; views only read state and enqueue steps (no external calls here)."""

import logging
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode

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
from autotarget.accounts.tasks import setup_tracking, sync_metrika
from autotarget.campaigns import history as ad_history
from autotarget.campaigns import regenerate
from autotarget.campaigns.models import AdDraft, AdDraftVersion
from autotarget.campaigns.tasks import (
    ADS_STEPS,
    CREATE_STEPS,
    queue_ads,
    queue_create,
    queue_fit_photos,
    set_advertiser,
)
from autotarget.core import jobs
from autotarget.pipeline import ads, forecast, geo, marking, photos, plan, semantics
from autotarget.pipeline.runner import latest_runs, progress
from autotarget.semantics import services as negative_words
from autotarget.semantics.services import selection as group_selection
from autotarget.semantics.tasks import SEMANTICS_STEPS, queue_recheck, queue_semantics, to_simple
from autotarget.stats import versions as sim_versions

from . import ad_settings, site_views, wizard
from . import history as versions
from .forms import SiteForm
from .models import Business, Profile, StepRun
from .profile_form import ProfileEditor, affects_generation
from .tasks import RESEARCH_STEPS, queue_research

log = logging.getLogger(__name__)

STEP_TITLES = {
    "collect": "Изучаем сайт и ищем отзывы о вас",
    "profile": "Составляем описание бизнеса",
    "seeds": "Подбираем, как люди ищут ваши услуги",
    "wordstat": "Смотрим статистику запросов в Яндексе",
    "judge": "Отбираем запросы ваших будущих клиентов",
    "forecast": "Узнаём цену перехода в Яндексе и делим ваш бюджет между услугами",
    "ads": "Пишем объявления и проверяем их",
    "photos": "Подбираем фото с вашего сайта",
    "images": "Рисуем картинки для услуг без фото",
    "keywords": "Готовим фразы, по которым покажем рекламу",
    "create": "Создаём кампанию, группы, запросы и объявления в Директе",
}
# what the waiting screen says while a step runs: a few lines that change, like a model thinking aloud
STEP_PHRASES = {
    "collect": [
        "Открываем ваш сайт",
        "Читаем страницы услуг",
        "Выписываем цены",
        "Ищем отзывы и упоминания о вас",
        "Смотрим карточку в Яндекс Картах",
        "Собираем телефоны и ссылки на запись",
        "Отбираем фото с сайта",
    ],
    "profile": [
        "Собираем описание бизнеса",
        "Выписываем услуги и цены",
        "Ищем, чем вы лучше других",
        "Проверяем, что каждый факт взят с сайта",
        "Уточняем город и адрес",
        "Ищем акции и гарантии",
    ],
    "seeds": [
        "Думаем, как люди ищут ваши услуги",
        "Подбираем слова, которыми ищут клиенты",
        "Вспоминаем разговорные названия услуг",
        "Добавляем запросы с городом и районом",
    ],
    "wordstat": [
        "Смотрим, сколько раз в месяц такое ищут",
        "Собираем похожие запросы",
        "Считаем спрос по каждой услуге",
        "Ищем запросы, о которых вы могли не подумать",
    ],
    "judge": [
        "Отделяем запросы ваших клиентов от случайных",
        "Убираем запросы про работу, обучение и «своими руками»",
        "Раскладываем запросы по услугам",
        "Отсекаем запросы про другие города",
        "Ищем запросы конкурентов и бесплатного",
        "Собираем слова, по которым рекламу не покажем",
    ],
    "forecast": [
        "Узнаём цену клика в Яндексе",
        "Делим бюджет между услугами",
        "Прикидываем, сколько будет переходов",
        "Выбираем услуги, где бюджет сработает лучше",
        "Сверяем прогноз с вашим бюджетом",
    ],
    "ads": [
        "Пишем объявления для каждой услуги",
        "Сверяем каждое обещание с вашим сайтом",
        "Переписываем строки, которые звучат неестественно",
        "Подбираем призыв под то, как вы работаете",
        "Проверяем длину заголовков",
        "Убираем одинаковые заголовки",
        "Ставим цену в заголовок, где она есть",
    ],
    "photos": ["Подбираем фото с вашего сайта", "Отсеиваем логотипы и баннеры", "Привязываем фото к услугам"],
    "images": [
        "Придумываем кадр для услуги без фото",
        "Рисуем картинку",
        "Проверяем, что на картинке нет надписей",
    ],
    "keywords": [
        "Готовим фразы, по которым покажем рекламу",
        "Убираем фразы, которые мешают друг другу",
        "Проверяем фразы по правилам Директа",
    ],
    "create": [
        "Создаём кампанию в вашем кабинете Директа",
        "Добавляем группы и фразы",
        "Загружаем объявления и фото",
        "Ставим лимит бюджета",
    ],
}
RUNNING_STAGES = {
    Business.Stage.COLLECTING: RESEARCH_STEPS,
    # one progress for «queries → ads → photos»: in the simple mode they run one after another
    Business.Stage.SEMANTICS: SEMANTICS_STEPS + ADS_STEPS,
    Business.Stage.ADS: SEMANTICS_STEPS + ADS_STEPS,
    Business.Stage.CREATING: CREATE_STEPS,
}
STAGE_TASKS = {  # the jobs behind a running stage, for a failure no step recorded
    Business.Stage.COLLECTING: ("research_business",),
    Business.Stage.SEMANTICS: ("semantics_business", "ads_business"),
    Business.Stage.ADS: ("ads_business",),
    Business.Stage.CREATING: ("create_campaign",),
}
RETRY = {
    Business.Stage.COLLECTING: queue_research,
    Business.Stage.SEMANTICS: queue_semantics,
    Business.Stage.ADS: queue_ads,
    Business.Stage.CREATING: lambda business: queue_create(business, business.plans.order_by("-version").first().pk),
}


TONE_ORDER = {"bad": 0, "warn": 1, "ok": 2, "run": 3, "idle": 4}
# key → (title, column class, value; None goes last either way, numbers start from the largest)
SORTS = {
    "name": ("Кампания", "", lambda c: str(c.business).lower()),
    "status": ("Состояние", "", lambda c: (not c.alert, TONE_ORDER.get(c.tone, 9), c.step)),
    "budget": ("Бюджет на период", "hide-m", lambda c: c.budget),
    "requests": ("Заявки", "r hide-m", lambda c: c.requests),
    "cost": ("Цена заявки", "r hide-m", lambda c: c.cost_per_request),
}
NUMERIC = ("budget", "requests", "cost")


def _sort_cards(cards: list, sort: str) -> list:
    key = sort.removeprefix("-")
    if key not in SORTS:
        return cards  # default: recently changed first
    value = SORTS[key][2]
    present = [c for c in cards if value(c) is not None]
    return sorted(present, key=value, reverse=sort.startswith("-")) + [c for c in cards if value(c) is None]


PER_PAGE = 10


def _qs(tab: str, query: str, sort: str, page: int = 1) -> str:
    params = {"tab": tab, "q": query, "sort": sort, "page": page if page > 1 else ""}
    return urlencode({k: v for k, v in params.items() if v})


def _pages(cards: list, number: str, tab: str, query: str, sort: str) -> tuple[list, list[dict]]:
    """Ten rows a page; one page — no pager at all."""
    from django.core.paginator import Paginator

    page = Paginator(cards, PER_PAGE).get_page(number)
    if page.paginator.num_pages < 2:
        return list(page), []
    links = [
        {"n": n, "qs": _qs(tab, query, sort, n), "on": n == page.number}
        for n in page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)
    ]  # «…» comes as Paginator.ELLIPSIS with an empty qs
    return list(page), [{**link, "qs": "" if isinstance(link["n"], str) else link["qs"]} for link in links]


def _sort_columns(tab: str, query: str, sort: str) -> list[dict]:
    """Table headers: a click sorts by the column, a second click flips the order."""
    columns = []
    for key, (title, css, _) in SORTS.items():
        active = sort.removeprefix("-") == key
        desc = sort.startswith("-") if active else key in NUMERIC
        flip = ("" if desc else "-") if active else ("-" if desc else "")
        columns.append({
            "key": key, "title": title, "css": css, "active": active, "desc": desc,
            "qs": _qs(tab, query, flip + key),
            "plain_qs": _qs(tab, query, ("-" if key in NUMERIC else "") + key),  # phone: a list, default order
        })  # fmt: skip
    return columns


def home(request):
    """The site's front page: the landing for a guest, the campaign list for a signed-in owner."""
    if not request.user.is_authenticated:
        return render(request, "site/home.html", {"dark_top": True})
    return business_list(request)


@login_required
def business_list(request):
    businesses = request.user.businesses.order_by("-updated_at")
    account = current_account(request)
    if account:
        businesses = businesses.filter(ad_account=account)
    for mark in ("sim_base", "sim_draft"):  # simulation versions are not campaigns
        businesses = businesses.exclude(ad_settings__contains={mark: True})
    view = wizard.overview(businesses, set(request.user.hidden_todos.values_list("key", flat=True)))
    query = request.GET.get("q", "").strip().lower()
    shown = view.cards
    if query:
        shown = [c for c in shown if query in str(c.business).lower() or query in c.business.site_url.lower()]
    tab = request.GET.get("tab", "all")

    def in_tab(c, key):
        return c.group == key or (key == "all" and c.group != "sim")

    sort = request.GET.get("sort", "")
    shown = _sort_cards([c for c in shown if in_tab(c, tab)], sort)
    shown, pages = _pages(shown, request.GET.get("page", 1), tab, query, sort)
    tabs = [(key, title, sum(1 for c in view.cards if in_tab(c, key))) for key, title in wizard.GROUPS]
    tabs = [t for t in tabs if t[0] != "sim" or t[2]]  # the simulations tab only when there are any
    return render(
        request,
        "businesses/list.html",
        {
            "view": view,
            "cards": shown,
            "tabs": tabs,
            "tab": tab,
            "query": query,
            "sort": sort if sort.removeprefix("-") in SORTS else "",
            "columns": _sort_columns(tab, query, sort),
            "pages": pages,
            "form": SiteForm(user=request.user, initial=_account_initial(request)),
        },
    )


@login_required
@require_POST
def hide_todo(request):
    """«Скрыть» on a to-do: gone from the home screen for good."""
    from autotarget.accounts.models import HiddenTodo

    key = request.POST.get("key", "")[:200]
    if key:
        HiddenTodo.objects.get_or_create(user=request.user, key=key)
    if request.htmx:
        return HttpResponse("")  # the row disappears in place
    return redirect("business_list")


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
    if business.stage == Business.Stage.PREVIEW:  # the ads are shown on step 2 first; step 3 once the owner moved on
        reviewed = business.ad_settings.get("reviewed") and not _missing_ads(business)
        return redirect("business_preview" if reviewed else "business_params", pk=pk)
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
    """«О бизнесе». «Сохранить» keeps the owner here and recomputes nothing; «Дальше» goes on (first time: starts the
    query search). Changes the queries and ads depend on only mark them stale — «Обновить» recomputes."""
    business = _own(request, pk)
    profile = business.profiles.first()
    if profile is None:
        return redirect("business_detail", pk=pk)
    if request.method == "POST":
        editor = ProfileEditor.from_post(request.POST, profile.data)
        if not editor.errors:
            go_next = request.POST.get("act") == "next"
            first_pass = business.stage == Business.Stage.PROFILE
            data = _with_checked_points(editor.to_data(profile.data), request.POST)
            if "contacts-form" in request.POST:  # the owner's own list replaces what the site gave
                data["contacts"] = {**(data.get("contacts") or {}), **_contacts_from(request.POST)}
            with transaction.atomic():
                if data != profile.data:
                    Profile.objects.create(
                        business=business, version=profile.version + 1, data=data, edited_by_user=True
                    )
                fields = ["name", "updated_at"]
                business.name = editor.name[:255]
                if not first_pass and affects_generation(profile.data, data):
                    business.stale = "queries"
                    fields.append("stale")
                if go_next and first_pass:
                    business.stage = Business.Stage.SEMANTICS
                    fields.append("stage")
                business.save(update_fields=fields)
            if go_next and first_pass:
                queue_semantics(business)
            if go_next:
                return redirect("business_detail", pk=pk)
            messages.success(request, "Сохранено. Описание можно поправить ещё раз или перейти дальше.")
            return redirect("business_profile", pk=pk)
    else:
        editor = ProfileEditor.from_data(profile.data)
    return render(
        request,
        "businesses/profile.html",
        {
            "business": business,
            "editor": editor,
            "contacts": _contacts_shown(profile.data.get("contacts") or {}),
            "photos": profile.data.get("photos", [])[:8],
            "site_read": profile.data.get("site_read"),
            "blocked_by_robots": profile.data.get("blocked_by_robots"),
            "points": profile.data.get("organizations", []),
            "rewrites_left": regenerate.left(business),
            "running": regenerate.running(business),
            "wizard_step": 1,
            "first_pass": business.stage == Business.Stage.PROFILE,
            "done_in": _done_in(business, RESEARCH_STEPS),
        },
    )


@login_required
@require_POST
def business_refresh(request, pk: int):
    """«Обновить»: the only way stale queries or ads are recomputed (the owner saw the notice and agreed)."""
    business = _own(request, pk)
    stale, business.stale = business.stale, ""
    if stale == "recheck":  # still running: nothing to do yet
        return redirect("business_params", pk=pk)
    if stale == "region" and request.POST.get("act") == "keep":  # «Оставить как есть»
        business.save(update_fields=["stale", "updated_at"])
        return redirect("business_params", pk=pk)
    if stale == "region":
        stale = "queries"
    if stale == "queries":
        business.stage = Business.Stage.SEMANTICS
    elif stale == "ads":
        business.stage = Business.Stage.ADS
    business.save(update_fields=["stale", "stage", "updated_at"])
    if stale == "queries":
        queue_semantics(business)
    elif stale == "ads":
        queue_ads(business)
    return redirect("business_detail", pk=pk)


@login_required
def business_stale(request, pk: int):
    """HTMX: the notice polls while the forecast is recomputed for new places; when done, the page reloads."""
    business = _own(request, pk)
    response = render(request, "businesses/_stale.html", {"business": business, "polling": True})
    if business.stale != "recheck":
        response["HX-Refresh"] = "true"
    return response


@login_required
def history_panel(request, pk: int, kind: str):
    """HTMX: the side panel with versions of the profile or of the ad copy."""
    business = _own(request, pk)
    if kind not in ("profile", "ads"):
        return HttpResponse(status=404)
    entries = versions.profile_entries(business) if kind == "profile" else versions.ad_entries(business)
    return render(
        request,
        "businesses/_history.html",
        {"business": business, "kind": kind, "entries": entries, "back": request.GET.get("back", "")},
    )


@login_required
@require_POST
def history_restore(request, pk: int, kind: str, version_id: int):
    """Rolls back by appending a NEW version with the old content; the history is never rewritten."""
    business = _own(request, pk)
    back = request.POST.get("back", "")
    if kind == "profile":
        done = versions.restore_profile(business, version_id) is not None
    elif kind == "ads":
        version = get_object_or_404(AdDraftVersion, pk=version_id, business=business)
        done = ad_history.restore(business, version) is not None
    else:
        return HttpResponse(status=404)
    if done:
        messages.success(request, "Прежняя версия возвращена — она сохранена как новая, история не потерялась.")
    else:
        messages.warning(request, "Эту версию вернуть нельзя: она уже текущая или этой услуги больше нет в плане.")
    return redirect(back if back.startswith("/") else reverse("business_detail", args=[pk]))


@login_required
@require_POST
def business_delete(request, pk: int):
    """Delete a campaign from the service, and from Direct if it was created there (in the background)."""
    from autotarget.campaigns.tasks import delete_business

    business = _own(request, pk)
    name = business.name or business.site_url
    if business.platform_objects.filter(kind="campaign").exists():
        jobs.defer(delete_business, pk, f"delete-{pk}", business_id=pk)
        messages.info(request, f"Удаляем «{name}» из Директа и из сервиса — через минуту кампания исчезнет из списка.")
    else:
        business.delete()
        messages.info(request, f"Кампания «{name}» удалена. Можно завести сайт заново.")
    return redirect("business_list")


@login_required
@require_POST
def business_mode(request, pk: int):
    """Simple ↔ expert at any step. Simple on the parameters screen means «the service decides»: groups are picked
    and the ads are written right away; expert only opens more settings, nothing is recomputed."""
    business = _own(request, pk)
    mode = request.POST.get("mode")
    if mode in Business.Mode.values and mode != business.mode:
        business.mode = mode
        fields = ["mode", "updated_at"]
        if mode == Business.Mode.AUTO and business.stage == Business.Stage.PARAMETERS and business.ad_settings:
            business.stage = to_simple(business)
            fields.append("stage")
        business.save(update_fields=fields)
        if "stage" in fields:
            queue_ads(business)
    back = request.POST.get("next", "")
    return redirect(back if back.startswith("/") else reverse("business_detail", args=[pk]))


@login_required
def business_params(request, pk: int):
    """«Реклама и бюджет»: where, when, what counts as a result, how much, which services — and, once written,
    the ads themselves. «Дальше» before the ads: write them; after: go to the check."""
    business = _own(request, pk)
    if not ad_settings.ready(business.ad_settings):
        return redirect("business_detail", pk=pk)
    if request.method == "GET":
        _fresh_metrika(business)
        profile = business.profiles.first()
        metrika = business.ad_account.metrika if business.ad_account else []
        if profile and ad_settings.refresh_goal(business.ad_settings, profile.data, metrika, business.site_url):
            business.save(update_fields=["ad_settings"])
        if business.stage == Business.Stage.PREVIEW and any(
            not p.get("fit") and not p.get("fit_tried") for p in business.ad_settings.get("photos") or []
        ):
            queue_fit_photos(business)  # once: a waiting job is not queued twice
    metrika = business.ad_account.metrika if business.ad_account else []
    clusters = list(business.clusters.order_by("-priority"))
    with_ads = business.stage == Business.Stage.PREVIEW
    if with_ads and request.method == "GET" and business.stale != "queries" and _missing_ads(business):
        if business.stale == "ads":  # the old «Обновить» notice: missing ads are now written without asking
            business.stale = ""
            business.save(update_fields=["stale"])
        queue_ads(business)  # once: a job already waiting is not queued again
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
            go_next = request.POST.get("act") == "next"
            region_changed = ad_settings.region_key(
                ad_settings.chosen_regions(business.ad_settings)
            ) != ad_settings.region_key(ad_settings.chosen_regions(settings))
            before = business.ad_settings
            drafts = _selected_drafts(business)  # the ads on the page the owner edited, before the services change
            with transaction.atomic():
                business.ad_settings = {**settings, "reviewed": before.get("reviewed", False)}
                fields = ["ad_settings", "updated_at"]
                negative_words.replace_negatives(business, negatives)
                if _selection_inputs(before) != _selection_inputs(settings):
                    # a plain «Save» keeps the groups as they are: the owner's last look (or the written ads) decide
                    selection = group_selection(clusters, settings)
                    for c in clusters:
                        c.is_selected = c.name in selection.selected
                    business.clusters.bulk_update(clusters, ["is_selected"])
                ready = _ads_ready(business, settings)
                if not with_ads and go_next:
                    business.stage = Business.Stage.PREVIEW if ready else Business.Stage.ADS
                    fields.append("stage")
                if region_changed and business.stale != "queries":
                    # other places: a quick recheck of the found queries now, a new search only if the owner wants
                    business.stale = "recheck"
                    fields.append("stale")
                business.save(update_fields=fields)
            if region_changed and business.stale == "recheck":
                queue_recheck(business)
            if with_ads:
                errors = list(_save_preview(request.POST, business, drafts, request.FILES).values())
                if not ready and business.stale not in ("queries", "recheck"):
                    queue_ads(business)  # new services get their ads at once; written ones and edits are kept
            if business.stage == Business.Stage.ADS and go_next:
                queue_ads(business)
            if not errors:
                if go_next and with_ads:
                    if business.stale == "recheck":
                        messages.error(request, "Пересчитываем прогноз для новых мест — это около 20 секунд.")
                        return redirect("business_params", pk=pk)
                    if _missing_ads(business) or business.stale in ("queries", "ads"):
                        messages.error(request, "Дождитесь объявлений для всех услуг — потом можно к проверке.")
                        return redirect("business_params", pk=pk)
                    business.ad_settings = {**business.ad_settings, "reviewed": True}
                    business.save(update_fields=["ad_settings"])
                    return redirect("business_preview", pk=pk)
                if go_next:
                    return redirect("business_detail", pk=pk)
                messages.success(request, "Сохранено. Можно поправить ещё раз или перейти дальше.")
                return redirect("business_params", pk=pk)
    return render(
        request,
        "businesses/params.html",
        {
            "business": business,
            "settings": settings,
            "errors": errors,
            "wizard_step": 2,
            "goal_choices": ad_settings.goal_groups(metrika, business.site_url),
            "start_label": date.fromisoformat(settings["start"]).strftime("%d.%m.%Y"),
            "goal_key": f"{settings['goal']['counter_id']}:{settings['goal']['goal_id']}"
            if settings.get("goal")
            else "",
            "negatives": negative_words.negatives_text(business),
            "negative_groups": negative_words.negative_groups(business),
            "why": ad_settings.why(settings, _profile_data(business)),
            "region_now": ad_settings.chosen_regions(settings),
            "simple": business.mode == Business.Mode.AUTO,
            "with_ads": with_ads,
            **tracking_context(business),
            "done_in": _done_in(business, RUNNING_STAGES[Business.Stage.ADS]) if with_ads else "",
            **(_ads_context(business) if with_ads else {}),
            **sim_versions.context(business),
            **_groups_context(business, clusters, settings),
        },
    )


METRIKA_FRESH = timedelta(minutes=10)


def _fresh_metrika(business: Business) -> None:
    """Counters and goals made in Metrika after the account was connected: re-read them, at most every 10 minutes."""
    account = business.ad_account
    if account is None or (account.metrika_synced_at and timezone.now() - account.metrika_synced_at < METRIKA_FRESH):
        return
    try:
        sync_metrika(ad_account_id=account.pk)
        account.refresh_from_db(fields=["metrika", "metrika_synced_at"])
    except Exception:  # Metrika is down or the token expired: the page shows what we have
        log.exception("metrika refresh failed for business %s", business.pk)


def _marking_run(business: Business) -> dict:
    """The last «send advertiser data» to Direct: shown as accepted for 10 minutes, or as the reason it failed."""
    run = latest_runs(business, ["advertiser"])["advertiser"]
    fresh = bool(run and run.finished_at and timezone.now() - run.finished_at < timedelta(minutes=10))
    return {"marking_run": run, "marking_fresh": fresh}


def tracking_context(business: Business) -> dict:
    """The Metrika counter of the site, its goals and the setup run — for the tracking block and page."""
    metrika = business.ad_account.metrika if business.ad_account else []
    counter = next(iter(ad_settings.site_counters(metrika, business.site_url)), None)
    run = latest_runs(business, ["tracking"])["tracking"]
    return {
        "counter": counter,
        "run": run,
        "busy": bool(run and run.status in (StepRun.Status.RUNNING, StepRun.Status.QUEUED)),
        "code": (business.ad_settings.get("tracking") or {}).get("code", ""),
        "goals": counter["goals"] if counter else [],
    }


def _profile_services(business: Business) -> list[str]:
    profile = business.profiles.first()
    return [s.get("name", "") for s in (profile.data.get("services") or [] if profile else []) if s.get("name")]


def _fit_view(photo: dict, services: list[str]) -> list[tuple[str, str, str]]:
    """Our model's estimate of how well a photo fits each service of the ad, in the ads' order:
    (service, word, tone); word and tone are empty where there is no estimate."""
    from autotarget.pipeline import photo_fit

    out = []
    for name in services:
        score = (photo.get("fit") or {}).get(name)
        if score is None:
            out.append((name, "", ""))
            continue
        word, tone = (
            ("хорошо подходит к этому объявлению", "ok")
            if score >= photo_fit.BIND
            else ("подходит частично: часть смысла объявления на фото не видна", "warn")
            if score >= photo_fit.FAIR
            else ("скорее не подходит к этому объявлению", "bad")
        )
        out.append((name, word, tone))
    return out


def _selected_drafts(business: Business) -> list[AdDraft]:
    return list(
        AdDraft.objects.filter(cluster__business=business, cluster__is_selected=True)
        .select_related("cluster")
        .order_by("-cluster__priority")
    )


def _missing_ads(business: Business) -> list[str]:
    """Services in the ad without an ad yet: they are being written; until then no check, no simulation, no Direct."""
    return list(
        business.clusters.filter(is_selected=True, ad_drafts__isnull=True)
        .order_by("-priority")
        .values_list("name", flat=True)
    )


def _ads_context(business: Business) -> dict:
    """The ad editor on step 2: every ad as it looks in search and the network, callouts, photos."""
    drafts = _selected_drafts(business)
    names = [d.cluster.name for d in drafts]
    library = [{**p, "fit_view": _fit_view(p, names)} for p in business.ad_settings.get("photos", [])]
    for p in library:
        p["fit_any"] = any(tone for *_, tone in p["fit_view"])
    for draft in drafts:  # the photo its network card shows: the group's own first
        own = photos.for_group(library, draft.cluster.name)  # only the photos chosen for this ad
        draft.photo_url = own[0]["url"] if own else ""
        draft.photo_urls = [p["url"] for p in own]  # Direct rotates them: the preview lets the owner flip through
    return {
        "rewrites_left": regenerate.left(business),
        "running": regenerate.running(business),
        "plan": plan.build(business),
        "library": library,
        "group_names": [d.cluster.name for d in drafts],
        "draw_groups": [(d.cluster.pk, d.cluster.name) for d in drafts],
        "draw_failed": _draw_failed(business),
        "draw_last": _draw_last(business),
        "drafts": drafts,
        "missing_ads": _missing_ads(business),
        "limits": {
            "title": ads.TITLE_MAX,
            "text": ads.TEXT_MAX,
            "callout": ads.CALLOUT_MAX,
            "sitelink_title": ads.SITELINK_TITLE_MAX,
            "sitelink_desc": ads.SITELINK_DESC_MAX,
        },
        "sitelink_rows": (list(business.ad_settings.get("sitelinks") or []) + [{}] * 4)[:4],
        "site": wizard.Card(business, "", "", "", None).site,
    }


@login_required
def business_ads_status(request, pk: int):
    """HTMX poll while ads for new services are written: nothing, then reload the page."""
    business = _own(request, pk)
    response = HttpResponse(status=204)
    if not _missing_ads(business):
        response = HttpResponse()
        response["HX-Refresh"] = "true"
    return response


@login_required
def business_jobs_wait(request, pk: int):
    """HTMX poll from _wait.html: nothing while the named jobs run, then reload the page."""
    business = _own(request, pk)
    if jobs.pending(business.pk, *request.GET.get("tasks", "").split()):
        return HttpResponse(status=204)
    return HttpResponse(headers={"HX-Refresh": "true"})


@login_required
@require_POST
def business_write_ads(request, pk: int):
    """«Написать ещё раз»: the ads for services that have none (if the first try got stuck)."""
    business = _own(request, pk)
    if business.stage == Business.Stage.PREVIEW and _missing_ads(business):
        queue_ads(business)
    return redirect(reverse("business_params", args=[pk]) + "#ads")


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
    """«Проверка и запуск»: the campaign in plain words, the forecast, marking, simulation and «Создать»."""
    business = _own(request, pk)
    if business.stage != Business.Stage.PREVIEW:
        return redirect("business_detail", pk=pk)
    missing = _missing_ads(business)
    if missing:
        messages.info(request, "Сначала дождитесь объявлений для всех услуг.")
        return redirect("business_params", pk=pk)
    current = plan.build(business)
    services = list(business.clusters.exclude(forecast={}))
    return render(
        request,
        "businesses/preview.html",
        {
            "business": business,
            "plan": current,
            "forecast": forecast.build(services, business.ad_settings),
            "services_why": _groups_context(business, services, business.ad_settings),
            "summary": plan.summary(current),
            "advertiser": business.ad_settings.get("advertiser"),
            "advertiser_types": marking.TYPES,
            **_marking_run(business),
            "wizard_step": 3,
            "simple": business.mode == Business.Mode.AUTO,
            **sim_versions.context(business),
            **site_views.context(business),
        },
    )


def _own_site(url: str, site_url: str) -> bool:
    from urllib.parse import urlparse

    host = lambda u: (urlparse(u).hostname or "").removeprefix("www.")  # noqa: E731
    return url.startswith(("http://", "https://")) and host(url) == host(site_url) != ""


def _save_preview(post, business: Business, drafts: list[AdDraft], files=None) -> dict[str, str]:
    """Owner's edits; the same moderation rules as for generated copy, except prices (the owner knows them)."""
    errors = {}
    before = {d.pk: (list(d.titles), list(d.texts)) for d in drafts}
    for draft in drafts:
        for kind, limit in (("titles", ads.TITLE_MAX), ("texts", ads.TEXT_MAX)):
            lines = [ads.clean(v) for v in post.getlist(f"ad-{draft.pk}-{kind}") if ads.clean(v)]
            for line in lines:
                problem = ads.owner_violation(line, limit)
                if problem:
                    errors[f"{draft.pk}-{kind}"] = f"«{line}»: {problem}"
            if lines:
                setattr(draft, kind, lines)
    ad_site = _profile_data(business).get("ad_url") or business.site_url
    for draft in drafts:  # where the ad leads: a page of the owner's own site
        landing = (post.get(f"ad-{draft.pk}-landing") or "").strip()
        if landing and landing != draft.cluster.landing_url:
            if not _own_site(landing, ad_site):
                errors[f"{draft.pk}-landing"] = f"Ссылка «{landing[:60]}» должна вести на вашу страницу {ad_site}"
            else:
                draft.cluster.landing_url = landing[:500]
                draft.cluster.save(update_fields=["landing_url"])
    if errors:
        return errors
    changed = [d for d in drafts if (d.titles, d.texts) != before[d.pk]]
    for draft in changed:
        draft.edited_by_user = True
        ad_history.ensure_baseline(draft, before[draft.pk])
    AdDraft.objects.bulk_update(drafts, ["titles", "texts", "edited_by_user"])
    for draft in changed:
        ad_history.record(draft, ad_history.Source.USER)
    settings = dict(business.ad_settings)
    settings["callouts"] = [c for c in (ads.clean(v) for v in post.getlist("callout")) if c][:4]
    if "sitelinks-form" in post:
        links, problem = _sitelinks_from(post, ad_site)
        if problem:
            errors["sitelinks"] = problem
        else:
            settings["sitelinks"] = links
    if "photos-form" in post:  # the photo block was on the page: an unchecked photo is switched off, never dropped
        on = set(post.getlist("photo-on"))
        settings["photos"] = [
            _photo_choice(p, p["url"] in on, post.getlist(f"photo-groups-{i}"))
            for i, p in enumerate(settings.get("photos", []))
        ]
    uploaded = False
    for upload in (files.getlist("photo-upload") if files else [])[:10]:
        photo, problem = photos.save_upload(business.pk, upload.read())
        if problem:
            errors["photos"] = f"Фото «{upload.name}»: {problem}."
        else:
            settings["photos"] = [photo, *settings.get("photos", [])]
            uploaded = True
    business.ad_settings = settings
    business.save(update_fields=["ad_settings", "updated_at"])
    if uploaded:
        queue_fit_photos(business)  # a new photo gets its scores against the ads in a few seconds
    return errors  # a rejected photo is reported; everything else is already saved


def _sitelinks_from(post, ad_site: str) -> tuple[list[dict], str]:
    """Quick links from the owner's rows; empty rows are dropped, each must lead to the owner's site."""
    links = []
    rows = zip(
        post.getlist("sitelink-title"), post.getlist("sitelink-desc"), post.getlist("sitelink-url"), strict=False
    )
    for title, desc, url in rows:
        title, desc, url = ads.clean(title), ads.clean(desc), url.strip()
        if not title and not url:
            continue
        if not title or not url:
            return [], "У быстрой ссылки нужны и название, и адрес."
        if len(title) > ads.SITELINK_TITLE_MAX or len(desc) > ads.SITELINK_DESC_MAX:
            return (
                [],
                f"Название быстрой ссылки — до {ads.SITELINK_TITLE_MAX} символов, "
                f"описание — до {ads.SITELINK_DESC_MAX}.",
            )
        if not _own_site(url, ad_site):
            return [], f"Быстрая ссылка «{title}» должна вести на ваш сайт {ad_site}"
        links.append({"title": title, "description": desc, "url": url[:500]})
    return links[:4], ""


def _selection_inputs(settings: dict) -> tuple:
    """What the choice of groups depends on and the owner can change on this screen."""
    return (
        settings.get("budget"),
        settings.get("end"),
        sorted(settings.get("excluded_groups", [])),
        sorted(settings.get("included_groups", [])),
        sorted((settings.get("priorities") or {}).items()),
        ad_settings.region_key(ad_settings.chosen_regions(settings)),
    )


def _photo_choice(photo: dict, on: bool, groups: list[str]) -> dict:
    """The owner's switch and services for a photo; a changed photo is the owner's from then on (photo_fit keeps it)."""
    changed = on != photo.get("enabled", True) or sorted(groups) != sorted(photo.get("groups", []))
    return {**photo, "enabled": on, "groups": groups, "owner": photo.get("owner") or changed}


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
                "included": c.name in settings.get("included_groups", []),
                "priority": (settings.get("priorities") or {}).get(c.name, ""),
                "clicks": round(int(c.forecast["clicks"]) * scale),
                "need": (Decimal(c.forecast["budget"]) * scale).quantize(Decimal(1)),
                "share": selection.allocation.get(c.name),
                "share_clicks": selection.clicks.get(c.name),
                "examples": list(c.queries.order_by("-frequency").values_list("phrase", "frequency")[:12]),
            }
        )
    rows.sort(key=lambda r: (not r["selected"], -r["clicks"]))
    bought = sum(selection.clicks.values())
    names = {c.name for c in clusters}
    return {
        "groups": rows,
        # services of the profile that got no queries at all: nobody searches for them in these words
        "no_demand": [s for s in _profile_services(business) if s not in names],
        "budget": Decimal(settings.get("budget") or 0),
        "bought_clicks": bought,
        "selected_count": len(selection.selected),
        "too_few_clicks": bool(selection.selected) and bought < semantics.MIN_LEARN_CLICKS,
        "recommended": semantics.round_budget(selection.recommended),
        "days": ad_settings.days(settings),
        "allocated": sum(selection.allocation.values(), Decimal(0)),
        "network": bool(settings.get("placements", {}).get("network")),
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
        jobs.defer(
            set_advertiser,
            business.pk,
            business_id=business.pk,
            kind=advertiser.kind,
            inn=advertiser.inn,
            name=advertiser.name,
        )
    return redirect(reverse("business_preview", args=[pk]) + "#advertiser")


@login_required
def business_tracking(request, pk: int):
    """«Счётчик Метрики»: create a counter and goals if needed, show the code and how to install it."""
    business = _own(request, pk)
    if request.method == "POST":
        setup_tracking.defer(business_id=business.pk)
        return redirect("business_tracking", pk=pk)
    context = {"business": business, **tracking_context(business), "back": request.GET.get("back", "")}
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
    """Settings whose options include the regions picked by search, so the form parser accepts them."""
    known = {str(r["id"]) for r in settings.get("region_options", [])}
    names = dict(zip(post.getlist("region"), post.getlist("region_name"), strict=False))
    added = []
    for region_id in dict.fromkeys(post.getlist("region")):
        if not region_id.isdigit() or region_id in known:
            continue
        region = geo.find(int(region_id), geo.dictionary() or [])
        if region is not None:  # the label with its region, as the owner saw it
            added.append({"id": region.id, "name": names.get(region_id) or region.name})
    return {**settings, "region_options": [*settings.get("region_options", []), *added]} if added else settings


def _ads_ready(business: Business, settings: dict) -> bool:
    """Every selected group already has its ad and final phrases, and photos are there if the network needs them."""
    selected = business.clusters.filter(is_selected=True)
    if not selected.exists() or selected.filter(keywords=[]).exists():
        return False
    if selected.exclude(ad_drafts__isnull=False).exists():
        return False
    return not settings["placements"].get("network") or bool(business.ad_settings.get("photos"))


def _with_checked_points(data: dict, post) -> dict:
    """The owner's choice of directory points to advertise (checkboxes `point-<id>`); the main one stays main
    while checked, else the first checked point becomes main."""
    points = [{**p, "checked": f"point-{p['id']}" in post} for p in data.get("organizations", [])]
    if points and not any(p["main"] and p["checked"] for p in points):
        for p in points:
            p["main"] = False
        first = next((p for p in points if p["checked"]), None)
        if first:
            first["main"] = True
    return {**data, "organizations": points}


def _draw_failed(business: Business) -> str:
    """Why the last «Нарисовать» of the last 15 minutes failed ('' — it did not)."""
    from datetime import timedelta

    from autotarget.campaigns.models import Regeneration

    last = business.regenerations.filter(kind="images").order_by("-created_at").first()
    recent = last and last.created_at >= timezone.now() - timedelta(minutes=15)
    if not recent or last.status != Regeneration.Status.FAILED:
        return ""
    return last.error.removeprefix("пожелание не подходит для рекламы: ").strip() or "нейросеть не ответила"


def _draw_last(business: Business) -> dict:
    """The last «Нарисовать» request, put back into the form: the owner fixes the wish instead of typing it again."""
    last = business.regenerations.filter(kind="images").order_by("-created_at").first()
    if not last:
        return {}
    refused = business.ad_settings.get("image_wish_refused") or {}
    wish = last.note
    return {
        "group": int(last.target.removeprefix("images:")) if last.target.startswith("images:") else None,
        "wish": wish,
        "refused": refused.get("why", "") if refused.get("wish") == wish else "",
    }


DONE_PHRASES = [
    "Фух! Справились за {t}. Мы работаем над тем, чтобы было ещё быстрее.",
    "Готово за {t}. Специалист потратил бы на это пару дней — а нам всё равно хочется быстрее.",
    "{t} — и всё готово. Кофе даже остыть не успел.",
    "Уложились в {t}. Следующую версию разгоним ещё.",
    "Готово! На это ушло {t}. Да, можно быстрее — уже работаем над этим.",
    "{t} на всё про всё. Нейросети старались, а мы их подгоняем.",
]


def _done_in(business: Business, names: list[str]) -> str:
    """«Фух, справились за …» for a round of steps that finished in the last 15 minutes; '' otherwise."""
    import random
    from datetime import timedelta

    runs = [r for r in latest_runs(business, names).values() if r and r.started_at and r.finished_at]
    if len(runs) != len(names) or any(r.status != StepRun.Status.DONE for r in runs):
        return ""
    runs.sort(key=lambda r: r.started_at)
    chain = [runs[-1]]  # the last unbroken run of steps: an owner's pause between stages is not our time
    for run in reversed(runs[:-1]):
        if (chain[0].started_at - run.finished_at).total_seconds() > 120:
            break
        chain.insert(0, run)
    start, end = chain[0].started_at, max(r.finished_at for r in chain)
    if timezone.now() - end > timedelta(minutes=15) or end < start:
        return ""
    seconds = int((end - start).total_seconds())
    took = f"{seconds // 60} мин {seconds % 60} с" if seconds >= 60 else f"{seconds} с"
    return random.choice(DONE_PHRASES).format(t=took)


CONTACT_KEYS = ("phones", "booking", "messengers")


def _contacts_from(post) -> dict:
    """One item per line; at most 5 of each, 200 characters each."""
    return {
        key: [line.strip()[:200] for line in post.get(f"contacts-{key}", "").splitlines() if line.strip()][:5]
        for key in CONTACT_KEYS
    }


def _contacts_shown(contacts: dict) -> dict:
    from autotarget.integrations.site_crawler import compact_links

    return {**contacts, "booking": compact_links(contacts.get("booking") or [])}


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
    first = next(iter(runs.values()), None)
    if first and first.started_at:  # a later step's run older than this round's first step is a past round: not yet
        runs = {
            n: r if r is None or not r.started_at or r.started_at >= first.started_at else None for n, r in runs.items()
        }
    failed_run = next((run for run in runs.values() if run and run.status == StepRun.Status.FAILED), None)
    failed = failed_run is not None or jobs.crashed(business.pk, *STAGE_TASKS.get(business.stage, ()))
    now = timezone.now()
    steps = [(STEP_TITLES[name], run, progress(run, now)) for name, run in runs.items()]
    current = next(
        (i for i, (_, run, _) in enumerate(steps) if run is None or run.status != StepRun.Status.DONE), len(steps) - 1
    )
    return {
        "business": business,
        "steps": steps,
        "current": steps[current][0] if steps else "",
        "current_phrases": STEP_PHRASES.get(list(runs)[current], [steps[current][0]]) if steps else [],
        # the stopwatch counts from this round's first step (the page is redrawn every 2 s, the start stays)
        "started_ms": int((first.started_at if first and first.started_at else now).timestamp() * 1000),
        "current_number": current + 1,
        "overall": sum(p for _, _, p in steps) // len(steps) if steps else 0,
        "failed": failed,
        "error": failed_run.error if failed_run else "",
        "wizard_step": {Business.Stage.SEMANTICS: 2, Business.Stage.ADS: 2, Business.Stage.CREATING: 3}.get(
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
