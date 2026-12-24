"""``branch.address_lines`` gets its empty value from the database too.

0037 made the column required, with a default only Django knows. The version that
is running while a release is prepared does not name the column when it adds a
branch, so it could not add one. ``{}`` is what the code means by "not looked up
yet". Existing rows stay as they are; the table is not rewritten.
"""
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tenants", "0038_money_18_digits")]
    # The old version keeps running after access 0023, while people decide about
    # refunds: "migrate access 0023" has to bring this too.
    run_before = [("access", "0023_branch_permission")]

    operations = [
        migrations.AlterField(
            model_name="branch",
            name="address_lines",
            field=models.JSONField(blank=True, db_default={}, default=dict, editable=False),
        ),
    ]
