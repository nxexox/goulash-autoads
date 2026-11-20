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
