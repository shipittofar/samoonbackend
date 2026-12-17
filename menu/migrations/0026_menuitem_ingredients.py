from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("menu", "0025_menu_import_sources"),
    ]

    operations = [
        migrations.AddField(
            model_name="menuitem", name="ingredients", field=models.JSONField(blank=True, default=list),
        ),
    ]
