"""Run the budget guard for one business now and explain the decision (also handy in a demo)."""

from django.core.management.base import BaseCommand

from autotarget.businesses.models import Business
from autotarget.engine import guard
from autotarget.stats.tasks import sync_and_guard


class Command(BaseCommand):
    help = "Sync statistics and run the budget guard for a business; --dry-run only explains the decision."

    def add_arguments(self, parser):
        parser.add_argument("business_id", type=int)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, business_id: int, dry_run: bool, **options):
        business = Business.objects.select_related("ad_account").get(pk=business_id)
        if not dry_run:
            sync_and_guard(business)
        v = guard.check(business)
        state = business.platform_objects.get(kind="campaign").last_state
        self.stdout.write(
            f"spent {v.spent} ₽ + next hour up to {v.next_hour_max} ₽ vs limit {v.limit} ₽ → "
            f"{'STOP' if v.must_stop else 'keep running'}; campaign state in Direct: {state.get('State')}"
        )
