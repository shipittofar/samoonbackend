"""Fetch city borders now (a branch's default service area).

    manage.py fetch_city_areas            # pending + failed ones due a retry
    manage.py fetch_city_areas --all      # every city again (e.g. new map server)
"""
import time

from django.core.management.base import BaseCommand

from tenants.models import CityArea, CityAreaStatus
from tenants.services.city_areas import LOOKUP_PAUSE_SECONDS, fetch_city_area, retry_due_city_areas


class Command(BaseCommand):
    help = "Look up the borders of the cities branches are in."

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true", help="Fetch every city again.")
        parser.add_argument("--limit", type=int, default=1000)

    def handle(self, *args, **options):
        if not options["all"]:
            count = retry_due_city_areas(limit=options["limit"])
            self.stdout.write(f"Fetched {count} city border(s).")
            return
        for i, area in enumerate(CityArea.objects.order_by("id")[: options["limit"]]):
            if i:
                time.sleep(LOOKUP_PAUSE_SECONDS)
            area = fetch_city_area(area)
            self.stdout.write(f"{area.name} ({area.country_code or '—'}): {area.status}")
        self.stdout.write(
            f"Ready: {CityArea.objects.filter(status=CityAreaStatus.READY).count()} / {CityArea.objects.count()}"
        )
