"""Negative words edited by the owner: one place for the wizard and the campaign screen."""

from autotarget.businesses.models import Business
from autotarget.pipeline import semantics

from .models import NegativeKeyword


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


def negatives_text(business: Business) -> str:
    return "\n".join(business.negative_keywords.order_by("phrase").values_list("phrase", flat=True))
