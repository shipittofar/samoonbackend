"""Payment rows for the orders already marked paid or refunded.

Adds rows only; no order is changed except the two new amount columns. Not one
long transaction: 500 orders at a time, and it can be run again (also as
``manage.py backfill_order_payments``).
"""
from django.db import migrations


def forwards(apps, schema_editor):
    from orders.services import payment_backfill

    payment_backfill.run(payment_backfill.Models(apps.get_model))


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("orders", "0018_payments_and_refunds"),
        ("wallet", "0006_commission_refund_kind"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
