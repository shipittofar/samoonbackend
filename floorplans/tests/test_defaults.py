"""Phase 6: floor plan defaults a superuser sets (palette fixtures, QR card template)."""
from django.test import TestCase

from floorplans.models import FixtureKind
from floorplans.services.defaults import SETTINGS_KEY
from floorplans.tests.test_floorplans import api
from orders.tests.test_console_websocket import make_tenant_with_owner, make_user
from platform_settings.models import PlatformSetting, PlatformSettingChange

URL = "/api/floor-plans/platform-defaults/"
CONSOLE = "/api/floor-plans/console/defaults/"


def body(**over):
    printed = {"size": "small", "show_branch": False, "show_details": True,
               "hint": {"fa": "  برای   سفارش اسکن کنید ", "en": "", "ar": ""}}
    printed.update(over.pop("print", {}))
    return {"fixture_kinds": ["wc", "entrance", "kitchen"], "print": printed, **over}


class DefaultsTests(TestCase):
    def setUp(self):
        self.root = make_user(is_superuser=True, is_staff=True)
        self.owner, _ = make_tenant_with_owner()

    def test_built_in_until_saved(self):
        res = api(self.owner).get(CONSOLE)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["fixture_kinds"], FixtureKind.values)
        self.assertEqual(res.data["print"], {"size": "medium", "show_branch": True, "show_details": True,
                                             "hint": {"fa": "", "en": "", "ar": ""}})
        admin = api(self.root).get(URL).data
        self.assertEqual(admin["choices"]["card_sizes"], ["small", "medium", "large"])
        self.assertEqual(admin["limits"], {"hint": 120})

    def test_save_cleans_orders_and_is_audited(self):
        res = api(self.root).put(URL, body(), format="json")
        self.assertEqual(res.status_code, 200, res.content)
        # The code's order, not the order sent; spaces squeezed.
        self.assertEqual(res.data["fixture_kinds"], ["entrance", "wc", "kitchen"])
        self.assertEqual(res.data["print"]["hint"]["fa"], "برای سفارش اسکن کنید")
        seen = api(self.owner).get(CONSOLE).data
        self.assertEqual(seen["fixture_kinds"], ["entrance", "wc", "kitchen"])
        self.assertEqual((seen["print"]["size"], seen["print"]["show_branch"]), ("small", False))
        change = PlatformSettingChange.objects.get(key=SETTINGS_KEY)
        self.assertIsNone(change.previous_value)
        self.assertEqual(change.changed_by, self.root)
        api(self.root).put(URL, body(print={"size": "large"}), format="json")
        self.assertEqual(PlatformSettingChange.objects.filter(key=SETTINGS_KEY).count(), 2)
        self.assertEqual(PlatformSetting.objects.get(key=SETTINGS_KEY).value["print"]["size"], "large")

    def test_rejects_bad_input(self):
        cases = [
            body(fixture_kinds=[]),
            body(fixture_kinds=["wc", "spaceship"]),
            body(fixture_kinds="wc"),
            body(print={"size": "huge"}),
            body(print={"show_branch": "yes"}),
            body(print={"hint": {"de": "x"}}),
            body(print={"hint": {"en": "x" * 121}}),
            body(print={"hint": {"en": 5}}),
            {"fixture_kinds": ["wc"]},
        ]
        for data in cases:
            with self.subTest(data=data):
                self.assertEqual(api(self.root).put(URL, data, format="json").status_code, 400)
        self.assertFalse(PlatformSetting.objects.filter(key=SETTINGS_KEY).exists())

    def test_broken_stored_value_falls_back(self):
        PlatformSetting.objects.create(key=SETTINGS_KEY, value={
            "fixture_kinds": ["gone", "bar"], "print": {"size": 3, "show_branch": "x", "hint": ["no"]},
        })
        seen = api(self.owner).get(CONSOLE).data
        self.assertEqual(seen["fixture_kinds"], ["bar"])
        self.assertEqual(seen["print"], {"size": "medium", "show_branch": True, "show_details": True,
                                         "hint": {"fa": "", "en": "", "ar": ""}})

    def test_permissions(self):
        self.assertEqual(api().get(CONSOLE).status_code, 401)
        self.assertEqual(api(self.owner).get(URL).status_code, 403)
        self.assertEqual(api(self.owner).put(URL, body(), format="json").status_code, 403)
        self.assertEqual(api().get(URL).status_code, 401)
