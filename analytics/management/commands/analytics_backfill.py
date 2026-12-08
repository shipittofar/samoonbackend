from django.core.management.base import BaseCommand

from analytics import stats


class Command(BaseCommand):
    help = (
        "Count the console analytics daily totals for every branch, from --days "
        "days ago up to yesterday. Celery keeps the last five weeks up to date; "
        "run this once after deploying to make older periods fast too."
    )

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=400, help="How many days back (default 400).")

    def handle(self, *args, **options):
        days = max(1, options["days"])
        done = stats.refresh_all(days_back=days)
        self.stdout.write(self.style.SUCCESS(f"Counted {days} days for {done} branches."))
