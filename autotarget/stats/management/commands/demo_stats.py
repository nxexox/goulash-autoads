"""Fill a business with marked demo statistics (contract 2.9): the screen is shown on data that is clearly labelled,
while the real path (Reports API → StatsDaily) stays the same."""

import random
from datetime import date, timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand

from autotarget.businesses.models import Business
from autotarget.stats.models import StatsDaily


class Command(BaseCommand):
    help = "Fill a business with demo statistics and mark it as demo."

    def add_arguments(self, parser):
        parser.add_argument("business_id", type=int)
        parser.add_argument("--days", type=int, default=10)

    def handle(self, business_id: int, days: int, **options):
        business = Business.objects.get(pk=business_id)
        settings = business.ad_settings
        goal = settings.get("goal") or {}
        start = date.fromisoformat(settings["start"])
        rng = random.Random(business_id)
        rows = []
        for i in range(days):
            clicks = rng.randint(8, 25)
            rows.append(
                StatsDaily(
                    business=business,
                    date=start + timedelta(days=i),
                    campaign_id=0,
                    network_type="SEARCH",
                    impressions=clicks * rng.randint(12, 30),
                    clicks=clicks,
                    cost=Decimal(clicks * rng.randint(18, 40)),
                    conversions={str(goal.get("goal_id", 0)): rng.randint(0, 3)} if goal else {},
                )
            )
        business.stats.all().delete()
        StatsDaily.objects.bulk_create(rows)
        business.is_demo = True
        business.save(update_fields=["is_demo"])
        self.stdout.write(f"{len(rows)} demo days for {business}")
