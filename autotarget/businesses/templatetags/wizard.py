from django import template

from autotarget.businesses import wizard

register = template.Library()


@register.simple_tag
def wizard_steps(business, current):
    return wizard.steps(business or None, current)  # screens before a business exists pass an empty value
