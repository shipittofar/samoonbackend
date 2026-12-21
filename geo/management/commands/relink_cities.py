from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Link branches, addresses, order addresses and business requests to their city id (safe to re-run)."

    def handle(self, *args, **options):
        from addresses.models import Address
        from geo.relink import relink
        from orders.models import OrderDeliveryAddress
        from tenants.models import Branch, BusinessRequest

        jobs = [
            ("branches", Branch, {"country_attr": "country_code"}),
            ("business requests", BusinessRequest, {"country_attr": None, "default_country": "IR", "province_field": None}),
            ("addresses", Address, {"country_attr": "country"}),
            ("order addresses", OrderDeliveryAddress, {"country_attr": "country"}),
        ]
        for label, model, kwargs in jobs:
            linked, missing = relink(model, **kwargs)
            self.stdout.write(f"{label}: {linked} linked, {len(missing)} names not recognised")
            for name in missing[:50]:
                self.stdout.write(f"  - {name}")
