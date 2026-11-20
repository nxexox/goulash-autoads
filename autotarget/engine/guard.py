"""Budget guard — the second line of defence after Direct's own period budget.

Runs hourly right after the statistics sync. If what is already spent plus the most that can be spent before the
next check reaches the owner's limit, the campaign is paused and the reason goes to the change log.

Worst case for the next hour: Direct may overspend a day's share by up to 30%, and our own data lags; we take
the larger of (a) twice the average hourly spend of today, (b) the period's daily share × 1.3 / 24 × 2, plus a
floor, so a quiet morning does not hide a fast afternoon.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.conf import settings as django_settings
from django.db.models import Sum
from django.utils import timezone

from autotarget.businesses.models import Business

DIRECT_DAILY_OVERSPEND = Decimal("1.3")
SAFETY = Decimal(2)


@dataclass(frozen=True)
class Verdict:
    spent: Decimal
    limit: Decimal
    next_hour_max: Decimal

    @property
    def must_stop(self) -> bool:
        return self.spent + self.next_hour_max >= self.limit


def check(business: Business, now=None) -> Verdict:
    now = now or timezone.localtime()
    settings = business.ad_settings
    start, end = date.fromisoformat(settings["start"]), date.fromisoformat(settings["end"])
    limit = Decimal(settings["budget"])
    period = business.stats.filter(date__gte=start, date__lte=end)
    spent = period.aggregate(total=Sum("cost"))["total"] or Decimal(0)
    today = period.filter(date=now.date()).aggregate(total=Sum("cost"))["total"] or Decimal(0)
    hours_today = Decimal(max(now.hour, 1))
    days = Decimal((end - start).days + 1)
    by_today = today / hours_today * SAFETY
    by_share = limit / days * DIRECT_DAILY_OVERSPEND / 24 * SAFETY
    floor = Decimal(django_settings.GUARD_FLOOR_RUB)  # rubles; raised temporarily to rehearse a stop live
    return Verdict(spent, limit, max(by_today, by_share, floor))
