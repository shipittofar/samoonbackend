"""Link cities saved as names ("بابل", "Babol", "شهر بابل") to their city id and canonical names."""
from django.db import migrations


def forwards(apps, schema_editor):
    import sys

    if "test" in sys.argv[1:2]:
        return
    from geo.relink import relink

    Branch = apps.get_model("tenants", "Branch")
    relink(Branch, country_attr="country_code")
    relink(apps.get_model("tenants", "BusinessRequest"), country_attr=None, default_country="IR", province_field=None)


class Migration(migrations.Migration):
    dependencies = [("tenants", "0031_branch_geo_city_branch_province_and_more"), ("geo", "0002_load_data")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
