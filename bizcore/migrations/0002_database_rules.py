"""History, decisions and events can only be added to (PostgreSQL triggers)."""
from django.db import migrations

from bizcore.db import APPEND_ONLY, append_only, postgres

TABLES = ("biz_audit", "biz_approval_decision", "biz_event")


class Migration(migrations.Migration):
    dependencies = [("bizcore", "0001_initial")]

    operations = [
        postgres(
            APPEND_ONLY + "".join(append_only(t) for t in TABLES),
            "".join(f"drop trigger {t}_append_only on {t};" for t in TABLES) + "drop function biz_append_only();",
        )
    ]
