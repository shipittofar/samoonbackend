from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("menu", "0024_menu_translations"),
    ]

    operations = [
        migrations.AddField(
            model_name="menuimport",
            name="source",
            field=models.CharField(
                choices=[("photos", "Photos"), ("pdf", "PDF file"), ("text", "Pasted text"), ("excel", "Excel file"),
                         ("link", "Web page"), ("voice", "Voice")],
                default="photos", max_length=10,
            ),
        ),
        migrations.AddField(model_name="menuimport", name="source_asset", field=models.UUIDField(blank=True, null=True)),
        migrations.AddField(model_name="menuimport", name="source_text", field=models.TextField(blank=True)),
        migrations.AddField(model_name="menuimport", name="source_url", field=models.URLField(blank=True, max_length=2000)),
        migrations.AddField(
            model_name="menuimport", name="audio_seconds", field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
