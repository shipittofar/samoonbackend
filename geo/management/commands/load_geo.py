from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Load or refresh provinces and cities from geo/data (safe to re-run)."

    def handle(self, *args, **options):
        from geo.loader import load

        provinces, cities = load(stdout=self.stdout)
        self.stdout.write(self.style.SUCCESS(f"{provinces} provinces, {cities} cities loaded."))
