"""Load every province and city (geo/data). Takes about a minute on a fresh database.

Skipped for test runs; ``manage.py load_geo`` reloads it any time.
"""
from django.db import migrations


def load(apps, schema_editor):
    import sys

    if "test" in sys.argv[1:2]:  # test databases build their own few rows
        return
    from geo.loader import load as load_rows

    load_rows(apps.get_model("geo", "Province"), apps.get_model("geo", "City"))


class Migration(migrations.Migration):
    dependencies = [("geo", "0001_initial")]

    operations = [migrations.RunPython(load, migrations.RunPython.noop)]
