from django import template

from autotarget.businesses import wizard

register = template.Library()


@register.simple_tag
def wizard_steps(business, current):
    return wizard.steps(business or None, current)  # screens before a business exists pass an empty value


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
