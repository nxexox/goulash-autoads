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
from autotarget.campaigns import history as ad_history
from autotarget.campaigns import regenerate
from autotarget.campaigns.models import AdDraft, AdDraftVersion
from autotarget.campaigns.tasks import ADS_STEPS, CREATE_STEPS, queue_ads, queue_create, set_advertiser
from autotarget.pipeline import ads, forecast, geo, marking, photos, plan, semantics
from autotarget.pipeline.runner import latest_runs, progress
from autotarget.semantics import services as negative_words
from autotarget.semantics.services import selection as group_selection
from autotarget.semantics.tasks import SEMANTICS_STEPS, queue_semantics, to_simple

from . import ad_settings, wizard
from . import history as versions
from .forms import RESULTS, SiteForm
from .models import Business, Profile, StepRun
from .profile_form import ProfileEditor, affects_generation
from .tasks import RESEARCH_STEPS, queue_research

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
    view = wizard.overview(businesses, set(request.user.hidden_todos.values_list("key", flat=True)))
    query = request.GET.get("q", "").strip().lower()
    shown = view.cards
    if query:
        shown = [c for c in shown if query in str(c.business).lower() or query in c.business.site_url.lower()]
    tab = request.GET.get("tab", "all")

    def in_tab(c, key):
        return c.group == key or (key == "all" and c.group != "sim")

    shown = [c for c in shown if in_tab(c, tab)]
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
        delete_business.configure(queueing_lock=f"delete-{pk}").defer(business_id=pk)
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
            go_next = request.POST.get("act") == "next"
            first_pass = business.stage == Business.Stage.PARAMETERS
            region_changed = (
                ad_settings.current_region(business.ad_settings)["id"] != ad_settings.current_region(settings)["id"]
            )
            before = business.ad_settings
            with transaction.atomic():
                business.ad_settings = settings
                fields = ["ad_settings", "updated_at"]
                negative_words.replace_negatives(business, negatives)
                if _selection_inputs(before) != _selection_inputs(settings):
                    # a plain «Save» keeps the groups as they are: the owner's last look (or the written ads) decide
                    selection = group_selection(clusters, settings)
                    for c in clusters:
                        c.is_selected = c.name in selection.selected
                    business.clusters.bulk_update(clusters, ["is_selected"])
                ready = _ads_ready(business, settings)
                if first_pass and go_next:
                    business.stage = Business.Stage.PREVIEW if ready else Business.Stage.ADS
                    fields.append("stage")
                elif not first_pass and business.stage == Business.Stage.PREVIEW:
                    # ads exist already: a new region needs new queries, new groups or photos need new ads —
                    # the owner is told and decides; nothing is recomputed silently
                    if region_changed:
                        business.stale = "queries"
                    elif not ready and business.stale != "queries":
                        business.stale = "ads"
                    fields.append("stale")
                business.save(update_fields=fields)
            if business.stage == Business.Stage.ADS and first_pass and go_next:
                queue_ads(business)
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
            "goal_choices": ad_settings.goal_choices(metrika, business.site_url),
            "start_label": date.fromisoformat(settings["start"]).strftime("%d.%m.%Y"),
            "goal_key": f"{settings['goal']['counter_id']}:{settings['goal']['goal_id']}"
            if settings.get("goal")
            else "",
            "negatives": negative_words.negatives_text(business),
            "negative_groups": negative_words.negative_groups(business),
            "why": ad_settings.why(settings, _profile_data(business)),
            "region_now": ad_settings.current_region(settings),
            "simple": business.mode == Business.Mode.AUTO,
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
        errors = _save_preview(request.POST, business, drafts, request.FILES)
        if not errors:
            return redirect("business_preview", pk=pk)
    current = plan.build(business)
    library = business.ad_settings.get("photos", [])
    for draft in drafts:  # the photo its network card shows: the group's own first
        own = photos.for_group(library, draft.cluster.name)  # only the photos chosen for this ad
        draft.photo_url = own[0]["url"] if own else ""
        draft.photo_urls = [p["url"] for p in own]  # Direct rotates them: the preview lets the owner flip through
    return render(
        request,
        "businesses/preview.html",
        {
            "rewrites_left": regenerate.left(business),
            "running": regenerate.running(business),
            "business": business,
            "plan": current,
            "library": library,
            "group_names": [d.cluster.name for d in drafts],
            "draw_groups": [(d.cluster.pk, d.cluster.name) for d in drafts],
            "draw_failed": _draw_failed(business),
            "draw_last": _draw_last(business),
            "done_in": _done_in(business, RUNNING_STAGES[Business.Stage.ADS]),
            "forecast": forecast.build(list(business.clusters.exclude(forecast={})), business.ad_settings),
            "services_why": _groups_context(
                business, list(business.clusters.exclude(forecast={})), business.ad_settings
            ),
            "summary": plan.summary(current),
            "drafts": drafts,
            "errors": errors,
            "limits": {"title": ads.TITLE_MAX, "text": ads.TEXT_MAX, "callout": ads.CALLOUT_MAX},
            "advertiser": business.ad_settings.get("advertiser"),
            "advertiser_types": marking.TYPES,
            "wizard_step": 3,
            "quick": business.mode == Business.Mode.AUTO,
            "site": wizard.Card(business, "", "", "", None).site,
            "why": ad_settings.why(business.ad_settings, _profile_data(business)),
            "region_now": ad_settings.current_region(business.ad_settings),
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
    region_before = ad_settings.current_region(business.ad_settings)["id"]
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
        if ad_settings.current_region(settings)["id"] != region_before:
            business.stale = "queries"  # the queries were searched for another region: the owner decides to update
        business.save(update_fields=["ad_settings", "brief", "stale", "updated_at"])
        negative_words.select_groups(business, settings, at_least_one=True, among=written.order_by("-priority"))
    return redirect("business_preview", pk=pk)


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
    for draft in drafts:  # where the ad leads: a page of the owner's own site
        landing = (post.get(f"ad-{draft.pk}-landing") or "").strip()
        if landing and landing != draft.cluster.landing_url:
            if not _own_site(landing, business.site_url):
                errors[f"{draft.pk}-landing"] = f"Ссылка «{landing[:60]}» должна вести на ваш сайт {business.site_url}"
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
    if "photos-form" in post:  # the photo block was on the page: an unchecked photo is switched off, never dropped
        on = set(post.getlist("photo-on"))
        settings["photos"] = [
            {**p, "enabled": p["url"] in on, "groups": post.getlist(f"photo-groups-{i}")}
            for i, p in enumerate(settings.get("photos", []))
        ]
    for upload in (files.getlist("photo-upload") if files else [])[:10]:
        photo, problem = photos.save_upload(business.pk, upload.read())
        if problem:
            errors["photos"] = f"Фото «{upload.name}»: {problem}."
        else:
            settings["photos"] = [photo, *settings.get("photos", [])]
    business.ad_settings = settings
    business.save(update_fields=["ad_settings", "updated_at"])
    return errors  # a rejected photo is reported; everything else is already saved


def _selection_inputs(settings: dict) -> tuple:
    """What the choice of groups depends on and the owner can change on this screen."""
    return (
        settings.get("budget"),
        settings.get("end"),
        sorted(settings.get("excluded_groups", [])),
        ad_settings.current_region(settings)["id"],
    )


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
                "share": selection.allocation.get(c.name),
                "share_clicks": selection.clicks.get(c.name),
                "examples": list(c.queries.order_by("-frequency").values_list("phrase", "frequency")[:12]),
            }
        )
    rows.sort(key=lambda r: (not r["selected"], -r["clicks"]))
    bought = sum(selection.clicks.values())
    return {
        "groups": rows,
        "budget": Decimal(settings.get("budget") or 0),
        "bought_clicks": bought,
        "selected_count": len(selection.selected),
        "too_few_clicks": bool(selection.selected) and bought < semantics.MIN_LEARN_CLICKS,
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
    failed = failed_run is not None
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
