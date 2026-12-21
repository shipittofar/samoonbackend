"""Link cities saved as names ("بابل", "Babol", "شهر بابل") to their city id and canonical names."""
from django.db import migrations


def forwards(apps, schema_editor):
    import sys

    if "test" in sys.argv[1:2]:
        return
    from geo.relink import relink

    relink(apps.get_model("orders", "OrderDeliveryAddress"), country_attr="country")


class Migration(migrations.Migration):
    dependencies = [("orders", "0016_orderdeliveryaddress_geo_city"), ("geo", "0002_load_data")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
