"""Simulation versions: every run keeps a frozen copy of the settings it ran with (the base). «Изменить» makes an
editable draft of a base (the same screens as a campaign before Direct), «Запустить симуляцию» on the draft runs it
as the next version, «В Директ» moves a version's settings into the real campaign. Drafts and bases are simulated
copies, never shown in the list of campaigns and never sent to Direct."""

from autotarget.businesses.models import Business
from autotarget.campaigns.models import AdDraft

KEEP_VERSIONS = 10
SIM_KEYS = ("simulated", "sim_base", "sim_draft", "sim_source", "sim_parent", "sim_variant")
MOVED = ("budget", "start", "end", "regions", "placements", "schedule", "goal")  # what «В Директ» changes in a live one


def is_draft(business: Business) -> bool:
    return bool(business.ad_settings.get("sim_draft"))


def source_of(business: Business) -> Business:
    """The real campaign behind a draft, a base or a simulation copy (itself for a real one)."""
    pk = business.ad_settings.get("sim_source")
    if pk:
        return Business.objects.filter(pk=pk, user=business.user).first() or business
    run = business.sim_runs.select_related("source").first()
    return run.source if run and run.source else business


def copy_of(business: Business, **marks) -> Business:
    """A copy before Direct: stage «Предпросмотр», marked simulated, linked to the real campaign."""
    from autotarget.stats.backtest import clone

    source = source_of(business)
    copy = clone(Business.objects.get(pk=business.pk), business.name)
    keep = {k: v for k, v in copy.ad_settings.items() if k not in SIM_KEYS}
    copy.ad_settings = {**keep, "simulated": True, "sim_source": source.pk, **marks}
    copy.stage = Business.Stage.PREVIEW
    copy.save(update_fields=["ad_settings", "stage"])
    return copy


def draft_from(run) -> Business:
    """«Изменить»: an editable copy of the version's settings."""
    return copy_of(run.base or run.source, sim_draft=True, sim_parent=run.pk)


def freeze(business: Business) -> Business:
    """The base of a new version: a draft stops being editable; a real campaign is copied as it is now."""
    if is_draft(business):
        business.ad_settings = {**business.ad_settings, "sim_draft": False, "sim_base": True}
        business.save(update_fields=["ad_settings"])
        return business
    return copy_of(business, sim_base=True)


def note(old: Business | None, new: Business) -> str:
    """«Что меняли» in a few words: against the version the draft came from, or the campaign itself."""
    if old is None:
        return "Как в кампании"
    a, b = old.ad_settings, new.ad_settings
    parts = []
    if str(a.get("budget")) != str(b.get("budget")):
        parts.append(f"бюджет {_rub(a.get('budget'))} → {_rub(b.get('budget'))}")
    if (a.get("start"), a.get("end")) != (b.get("start"), b.get("end")):
        parts.append(f"срок до {b.get('end', '')[8:10]}.{b.get('end', '')[5:7]}")
    if [r.get("id") for r in a.get("regions", [])] != [r.get("id") for r in b.get("regions", [])]:
        parts.append("регион: " + ", ".join(r.get("name", "") for r in b.get("regions", [])))
    if a.get("placements") != b.get("placements"):
        parts.append("места показа")
    if a.get("schedule") != b.get("schedule"):
        parts.append("расписание")
    if (a.get("goal") or {}).get("goal_id") != (b.get("goal") or {}).get("goal_id"):
        parts.append("цель")
    groups_a, groups_b = _groups(old), _groups(new)
    if set(groups_a) != set(groups_b):
        parts.append(f"услуг {len(groups_a)} → {len(groups_b)}")
    edited = sum(1 for name, texts in groups_b.items() if name in groups_a and groups_a[name] != texts)
    if edited:
        parts.append(f"объявления: {edited}")
    return "; ".join(parts) or "Без изменений"


def best(runs) -> int | None:
    """The version with most requests, cheaper first on a tie."""
    done = [r for r in runs if r.status == "done" and (r.result.get("range") or {}).get("conversions")]
    if not done:
        return None

    def key(r):
        rng = r.result["range"]
        cpa = rng.get("cpa") or [float("inf")] * 2
        return (-sum(rng["conversions"]) / 2, sum(cpa) / 2)

    return min(done, key=key).pk


def prune(source: Business) -> None:
    """Only the last ten versions stay; older copies and bases go."""
    from autotarget.stats.models import SimRun

    for run in SimRun.objects.filter(source=source).order_by("-started_at")[KEEP_VERSIONS:]:
        for copy in (run.business, run.base):
            if copy is not None and copy.pk != source.pk and copy.ad_settings.get("simulated"):
                copy.delete()
        SimRun.objects.filter(pk=run.pk).delete()


def apply(run) -> str:
    """«В Директ»: the version's settings go to the real campaign. Before Direct — everything (settings, services,
    ad texts); in Direct — budget, period, region, placements, schedule and goal through the usual change, which the
    worker sends. Returns what the owner is told."""
    from autotarget.campaigns.tasks import queue_action

    source, base = run.source, run.base
    if base is None or source is None:
        return "Эта версия уже недоступна."
    picked = {k: v for k, v in base.ad_settings.items() if k not in SIM_KEYS}
    if source.stage == Business.Stage.PREVIEW:
        scores = {p["url"]: p["fit"] for p in source.ad_settings.get("photos") or [] if p.get("fit")}
        if "photos" in picked:  # the version's copy of the library: keep the scores the campaign already has
            picked["photos"] = [
                {**p, "fit": p.get("fit") or scores.get(p["url"]), "fit_tried": False} for p in picked["photos"]
            ]
        source.ad_settings = {**source.ad_settings, **picked}
        source.save(update_fields=["ad_settings", "updated_at"])
        theirs = {c.name: c for c in base.clusters.prefetch_related("ad_drafts")}
        for cluster in source.clusters.prefetch_related("ad_drafts"):
            other = theirs.get(cluster.name)
            if other is None:
                continue
            if cluster.is_selected != other.is_selected:
                cluster.is_selected = other.is_selected
                cluster.save(update_fields=["is_selected"])
            for mine, its in zip(cluster.ad_drafts.all(), other.ad_drafts.all(), strict=False):
                if (mine.titles, mine.texts, mine.is_enabled) != (its.titles, its.texts, its.is_enabled):
                    AdDraft.objects.filter(pk=mine.pk).update(
                        titles=its.titles, texts=its.texts, is_enabled=its.is_enabled, edited_by_user=True
                    )
        return "Настройки версии перенесены. Проверьте и нажмите «Создать рекламу в Директе»."
    if source.stage in (Business.Stage.CREATED, Business.Stage.LAUNCHED):
        new = {**source.ad_settings, **{k: picked[k] for k in MOVED if k in picked}}
        negatives = list(source.negative_keywords.values_list("phrase", flat=True))
        queue_action(source, "settings", new=new, negatives=negatives)
        return (
            "Отправили в Директ бюджет, срок, регион, места показа, расписание и цель этой версии. "
            "Услуги и тексты объявлений в работающей кампании меняются на её экранах."
        )
    return "Кампания ещё готовится — перенести настройки можно на предпросмотре."


def context(business: Business) -> dict:
    """What the «Симуляции» block shows on any page of the campaign, its drafts and copies."""
    source = source_of(business)
    runs = list(source.sim_sources.select_related("business", "base").order_by("-started_at")[:KEEP_VERSIONS])
    for n, run in enumerate(runs):
        run.number = len(runs) - n
    return {"source": source, "sim": runs[0] if runs else None, "runs": runs, "best_id": best(runs),
            "draft": is_draft(business)}  # fmt: skip


def _groups(business: Business) -> dict[str, list]:
    drafts = AdDraft.objects.filter(cluster__business=business, cluster__is_selected=True).select_related("cluster")
    out: dict[str, list] = {}
    for d in drafts:
        out.setdefault(d.cluster.name, []).append((d.titles, d.texts, d.is_enabled))
    return out


def _rub(value) -> str:
    try:
        return f"{int(float(value)):,}".replace(",", " ") + " ₽"
    except (TypeError, ValueError):
        return "—"
