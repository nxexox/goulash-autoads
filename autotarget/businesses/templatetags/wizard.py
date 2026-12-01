from django import template

from autotarget.businesses import wizard

register = template.Library()


@register.simple_tag
def wizard_steps(business, current):
    return wizard.steps(business or None, current)  # screens before a business exists pass an empty value


@register.simple_tag
def jobs_pending(business, tasks: str) -> bool:
    """`{% jobs_pending business "sync_one fit_photos" as busy %}` — background work this page waits for."""
    from autotarget.core import jobs

    return bool(business and business.pk) and jobs.pending(business.pk, *tasks.split())


@register.filter
def plural(n, forms: str) -> str:
    """{{ n|plural:"день,дня,дней" }} → «5 дней»."""
    from autotarget.pipeline.plan import plural as plural_

    one, few, many = forms.split(",")
    return plural_(int(n or 0), one, few, many)


@register.filter
def iso_date(value) -> str:
    """{{ "2026-11-26"|iso_date }} → «26.11.2026»; anything else is shown as is."""
    from datetime import date

    try:
        return date.fromisoformat(str(value)).strftime("%d.%m.%Y")
    except ValueError:
        return value


@register.filter
def split(value: str) -> list[str]:
    """`'a b c'|split` — a list literal for `in` checks in templates."""
    return str(value).split()


@register.filter
def region_key(regions) -> str:
    from autotarget.businesses.ad_settings import region_key as key

    return key(regions or [])


@register.filter
def tojson(value) -> str:
    import json

    return json.dumps(value, ensure_ascii=False)


@register.filter
def span(pair) -> str:
    """(low, high) → «3 200–6 579», or one number when they are equal («0», not «0–0»)."""

    def n(v) -> str:
        return f"{int(v):,}".replace(",", " ")

    low, high = pair
    return n(low) if int(low) == int(high) else f"{n(low)}–{n(high)}"
