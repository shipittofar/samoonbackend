"""settings.INVENTORY_INSTALLED: a release does not bring the inventory base.

The suite runs both ways (``scripts/run_tests.py`` and ``--without-inventory``);
these tests hold in both."""
import json
import os
import subprocess
import sys

from django.apps import apps
from django.conf import settings
from django.test import SimpleTestCase, TestCase

from access.models import RolePermission
from scripts.run_tests import INVENTORY, ROOT

ADDRESSES = ("/api/modules/", "/api/approvals/", "/api/inventory/")
# On top of fe9a99b, the version a release starts from.
RELEASE = {
    "wallet.0006_commission_refund_kind", "orders.0018_payments_and_refunds", "orders.0019_backfill_payments",
    "tenants.0038_money_18_digits", "tenants.0039_address_lines_db_default", "access.0022_inventory_roles",
    "access.0023_branch_permission", "access.0024_refund_by_name", "menu.0029_money_18_digits",
    "settlement.0003_refunds",
}
LOOK = """
import json, django
django.setup()
from django.apps import apps
from django.db.migrations.loader import MigrationLoader
from django.urls import get_resolver
print("RESULT" + json.dumps({
    "apps": sorted(a.label for a in apps.get_app_configs()),
    "migrations": sorted(".".join(k) for k in MigrationLoader(None).graph.nodes),
    "addresses": [str(p.pattern) for p in get_resolver().url_patterns],
}))
"""


def started_with(value: str) -> dict:
    """The real settings in a process of their own; an empty value = not set, also when a .env names it."""
    env = {**os.environ, "INVENTORY_INSTALLED": value, "DJANGO_SETTINGS_MODULE": "SmartRestaurant.settings",
           "DJANGO_DEBUG": "True", "PYTHONIOENCODING": "utf-8"}
    done = subprocess.run([sys.executable, "-c", LOOK], cwd=ROOT, env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=120)
    lines = [x for x in done.stdout.splitlines() if x.startswith("RESULT")]
    if done.returncode or not lines:
        raise AssertionError(done.stderr[-2000:])
    return json.loads(lines[0].removeprefix("RESULT"))


class StartTests(SimpleTestCase):
    def test_off_unless_asked_for(self):
        for value in ("", "0", "false"):
            found = started_with(value)
            self.assertFalse(set(INVENTORY) & set(found["apps"]), value)
            self.assertFalse([m for m in found["migrations"] if m.split(".")[0] in INVENTORY], value)
            self.assertFalse({a.strip("/") + "/" for a in ADDRESSES} & set(found["addresses"]), value)
            self.assertLessEqual(RELEASE, set(found["migrations"]), value)

    def test_on_when_asked_for(self):
        found = started_with("1")
        self.assertLessEqual(set(INVENTORY), set(found["apps"]))
        self.assertEqual(len([m for m in found["migrations"] if m.split(".")[0] in INVENTORY]), 7)
        self.assertLessEqual({a.strip("/") + "/" for a in ADDRESSES}, set(found["addresses"]))


class RunningTests(TestCase):
    def test_apps_and_addresses_go_together(self):
        tenant = "00000000-0000-0000-0000-000000000000"
        for label in INVENTORY:
            self.assertEqual(apps.is_installed(label), settings.INVENTORY_INSTALLED, label)
        for path in (f"/api/modules/tenants/{tenant}/", f"/api/approvals/tenants/{tenant}/requests/",
                     f"/api/inventory/tenants/{tenant}/sites/"):
            self.assertEqual(self.client.get(path).status_code, 401 if settings.INVENTORY_INSTALLED else 404, path)

    def test_roles_are_the_same_either_way(self):
        """access 0022 comes with every release: refunds build on it."""
        held = set(RolePermission.objects.filter(role__slug="manager").values_list("permission__slug", flat=True))
        self.assertIn("inventory.view", held)
        self.assertNotIn("payments.refund", held)
