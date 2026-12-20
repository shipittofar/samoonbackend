"""Link existing branches to their city's border record (fetched later by the
daily `retry_city_areas` job or `manage.py fetch_city_areas`)."""
from django.db import migrations


def _key(name):
    text = (name or "").replace("‌", " ").replace("ي", "ی").replace("ك", "ک").replace("ة", "ه")
    return " ".join(text.lower().split())[:120]


def link(apps, schema_editor):
    Branch = apps.get_model("tenants", "Branch")
    CityArea = apps.get_model("tenants", "CityArea")
    for branch in Branch.objects.exclude(city="").only("id", "city", "country_code"):
        key = _key(branch.city)
        if not key:
            continue
        area, _ = CityArea.objects.get_or_create(
            country_code=(branch.country_code or "").upper()[:2],
            key=key,
            defaults={"name": " ".join(branch.city.split())[:120]},
        )
        Branch.objects.filter(id=branch.id).update(city_area=area)


class Migration(migrations.Migration):
    dependencies = [("tenants", "0028_city_areas")]
    operations = [migrations.RunPython(link, migrations.RunPython.noop)]
