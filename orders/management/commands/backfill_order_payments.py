"""Payment rows for orders marked paid before payments were recorded.

Safe to run again at any time (for example after going back to an older
version and forward again): it only adds what is missing.
"""
from django.apps import apps
from django.core.management.base import BaseCommand

from orders.models import Order, OrderStatus, PaymentMethod, PaymentStatus
from orders.services import payment_backfill


class Command(BaseCommand):
    help = "Record payments (and refunds) missing for orders that are marked paid or refunded."

    def add_arguments(self, parser):
        parser.add_argument("--check", action="store_true", help="Only count; write nothing.")

    def handle(self, *args, **options):
        m = payment_backfill.Models(apps.get_model)
        if options["check"]:
            self.stdout.write(f"Orders without complete payment rows: {payment_backfill.missing(m).count()}")
        else:
            result = payment_backfill.run(m)
            self.stdout.write(f"Orders checked: {result['orders']}, recorded: {result['recorded']}")
        # The version before partial refunds would not give the rest back when
        # it cancels these, and would settle them wrongly when they are done.
        half = Order.objects.filter(
            payments__method=PaymentMethod.WALLET, refunded_amount__gt=0, settlement__isnull=True
        ).exclude(status=OrderStatus.CANCELLED).exclude(payment_status=PaymentStatus.REFUNDED).distinct()
        self.stdout.write(
            f"Partly refunded wallet orders still open (finish or cancel before going back a version): {half.count()}"
        )
        for number in half.values_list("order_number", flat=True):
            self.stdout.write(f"  {number}")
        # Delivered by that version after a partial refund: it did not see the
        # wallet payment, so the held money was not released. Never corrected here.
        wrong = Order.objects.filter(
            payments__method=PaymentMethod.WALLET, refunded_amount__gt=0, settlement__via_wallet=False
        ).distinct()
        self.stdout.write(f"Partly refunded wallet orders settled as not paid by wallet (to be checked): {wrong.count()}")
        for number in wrong.values_list("order_number", flat=True):
            self.stdout.write(f"  {number}")
        kept = Order.objects.filter(status=OrderStatus.CANCELLED, payment_status=PaymentStatus.PAID).count()
        self.stdout.write(f"Cancelled orders still marked paid (refund to be checked by the business): {kept}")
