"""Fill Branch.country_code from the free-text country already saved."""
from django.db import migrations


def fill(apps, schema_editor):
    from tenants.countries import resolve_country_code

    Branch = apps.get_model("tenants", "Branch")
    for branch in Branch.objects.exclude(country="").only("id", "country", "country_code").iterator():
        code = resolve_country_code(branch.country)
        if code and code != branch.country_code:
            Branch.objects.filter(pk=branch.pk).update(country_code=code)


class Migration(migrations.Migration):
    dependencies = [("tenants", "0024_branch_country_code")]

    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
