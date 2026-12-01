"""Negative words edited by the owner: one place for the wizard and the campaign screen."""

from decimal import Decimal

from autotarget.businesses.models import Business
from autotarget.pipeline import semantics

from .models import Cluster, NegativeKeyword


def parse_lines(text: str) -> list[str]:
    """One word or phrase per line, normalized, without duplicates, in the owner's order."""
    return list(dict.fromkeys(semantics.normalize(line) for line in text.splitlines() if semantics.normalize(line)))


def replace_negatives(business: Business, phrases: list[str]) -> None:
    """The list becomes exactly what the owner left; new lines are marked as the owner's."""
    current = set(business.negative_keywords.values_list("phrase", flat=True))
    business.negative_keywords.exclude(phrase__in=phrases).delete()
    NegativeKeyword.objects.bulk_create(
        [
            NegativeKeyword(business=business, phrase=p, source=NegativeKeyword.Source.USER)
            for p in phrases
            if p not in current
        ]
    )


def negative_groups(business: Business) -> list[dict]:
    """Negative words grouped by why they block junk, biggest groups first; the owner's own words last."""
    groups: dict[str, list] = {}
    for n in business.negative_keywords.order_by("phrase"):
        key = "user" if n.source == NegativeKeyword.Source.USER else (n.category or "other")
        groups.setdefault(key, []).append({"phrase": n.phrase, "reason": n.reason})
    titles = {**semantics.CATEGORIES, "user": "Добавлены вами"}
    ordered = sorted((k for k in groups if k not in ("user", "other")), key=lambda k: -len(groups[k])) + [
        k for k in ("other", "user") if k in groups
    ]
    return [{"code": k, "title": titles.get(k, "Другое"), "words": groups[k]} for k in ordered]


def negatives_text(business: Business) -> str:
    return "\n".join(business.negative_keywords.order_by("phrase").values_list("phrase", flat=True))


def selection(clusters, settings: dict) -> semantics.Selection:
    """Which groups the budget covers for these settings (the owner's exclusions respected)."""
    from autotarget.businesses import ad_settings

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
        set(settings.get("included_groups", [])),
        settings.get("priorities") or {},
    )


def select_groups(business: Business, settings: dict, *, at_least_one: bool = False, among=None) -> list[str]:
    """Marks the groups the budget covers; quick mode always keeps the best group so the campaign is not empty."""
    clusters = list(among if among is not None else business.clusters.order_by("-priority"))
    chosen = selection(clusters, settings).selected
    if not chosen and at_least_one and clusters:
        chosen = [max(clusters, key=lambda c: c.priority).name]
    for c in clusters:
        c.is_selected = c.name in chosen
    Cluster.objects.bulk_update(clusters, ["is_selected"])
    return chosen
