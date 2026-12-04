"""Platform presets: ready-made hours, reservation rules and website designs."""
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from access.tests.helpers import make_user

ADMIN = "/api/superadmin/presets"
OWNER = "/api/platform/presets"
WEEK = [
    {"day": d, "open": "08:00", "close": "22:00", "isClosed": d == "Friday"}
    for d in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
]


class PresetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user(is_superuser=True, is_staff=True)
        self.owner = make_user()
        self.client = APIClient()
        self.client.force_authenticate(self.root)

    def create(self, kind, body, status=201):
        res = self.client.post(f"{ADMIN}/{kind}/", body, format="json")
        self.assertEqual(res.status_code, status, res.content)
        return res.json()

    def test_working_hours_are_validated_and_stored_in_week_order(self):
        hours = self.create("working_hours", {"name": "کافه ۸ تا ۲۲", "data": {"days": list(reversed(WEEK))}})
        self.assertEqual([d["day"] for d in hours["data"]["days"]][0], "Monday")
        friday = next(d for d in hours["data"]["days"] if d["day"] == "Friday")
        self.assertTrue(friday["isClosed"])
        self.create("working_hours", {"name": "x", "data": {"days": WEEK[:6]}}, status=400)
        bad = [dict(d, open="23:00") if d["day"] == "Monday" else d for d in WEEK]
        self.create("working_hours", {"name": "x", "data": {"days": bad}}, status=400)
        self.create("working_hours", {"name": "x", "data": {"days": WEEK + [WEEK[0]]}}, status=400)

    def test_reservation_rules_follow_the_rule_limits(self):
        rules = self.create("reservation_rules", {"name": "شام شلوغ", "data": {"slot_minutes": 30, "duration_minutes": 90, "max_concurrent": None}})
        self.assertEqual(rules["data"], {"slot_minutes": 30, "duration_minutes": 90})
        self.create("reservation_rules", {"name": "x", "data": {"slot_minutes": 1}}, status=400)
        self.create("reservation_rules", {"name": "x", "data": {"unknown": 5}}, status=400)
        self.create("reservation_rules", {"name": "x", "data": {}}, status=400)

    @override_settings(WEBSITE_BUILDER_LOCKED=False)
    def test_website_design_keeps_only_design_choices(self):
        design = self.create("website_layout", {"name": "مینیمال", "data": {
            "brandTheme": "minimal",
            "theme": {"borderRadius": "lg", "cardStyle": "flat", "secret": "x"},
            "heroConfig": {"layout": "split", "alignment": "center", "backgroundImage": "https://x/y.jpg",
                           "backgroundVideo": "https://x/v.mp4"},
            "sections": [{"key": "hero", "enabled": True, "order": 0}, {"key": "about", "enabled": False, "order": 1}],
            "navItems": [{"key": "menu", "enabled": True, "order": 0, "label": "Our menu"}],
            "hero": {"headline": "My cafe"}, "about": {"text": "Private"}, "image": "https://logo",
        }})["data"]
        self.assertEqual(set(design), {"brandTheme", "theme", "heroConfig", "sections", "navItems"})
        self.assertEqual(design["theme"], {"borderRadius": "lg", "cardStyle": "flat"})
        self.assertNotIn("backgroundImage", design["heroConfig"])
        self.assertNotIn("label", design["navItems"][0])
        self.assertFalse(design["sections"][1]["enabled"])
        self.create("website_layout", {"name": "x", "data": {"hero": {"headline": "only text"}}}, status=400)

    def test_owners_read_active_presets_for_their_type_in_their_language(self):
        self.create("working_hours", {"name": "کافه", "business_types": ["cafe"], "data": {"days": WEEK},
                                      "translations": {"en": {"name": "Cafe hours"}}})
        self.create("working_hours", {"name": "همه", "data": {"days": WEEK}})
        self.create("working_hours", {"name": "رستوران", "business_types": ["restaurant"], "data": {"days": WEEK}})
        hidden = self.create("working_hours", {"name": "پنهان", "is_active": False, "data": {"days": WEEK}})
        self.client.force_authenticate(self.owner)
        rows = self.client.get(f"{OWNER}/working_hours/", {"business_types": "cafe", "language": "en"}).json()
        self.assertCountEqual([r["name"] for r in rows], ["Cafe hours", "همه"])
        self.assertEqual(rows[0]["data"]["days"][0]["day"], "Monday")  # stored in week order
        self.assertNotIn(hidden["id"], [r["id"] for r in rows])
        self.assertEqual(len(self.client.get(f"{OWNER}/working_hours/").json()), 3)

    def test_only_superusers_manage_presets(self):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(f"{ADMIN}/working_hours/", {"name": "x", "data": {"days": WEEK}}, format="json").status_code, 403)
        self.assertEqual(self.client.get(f"{ADMIN}/working_hours/").status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(f"{OWNER}/working_hours/").status_code, 401)
        self.client.force_authenticate(self.root)
        self.assertEqual(self.client.get(f"{ADMIN}/nope/").status_code, 400)

    def test_edit_revalidates_data_and_kind_is_fixed(self):
        preset = self.create("reservation_rules", {"name": "a", "data": {"slot_minutes": 30}})
        url = f"{ADMIN}/reservation_rules/{preset['id']}/"
        self.assertEqual(self.client.patch(url, {"name": "b"}, format="json").json()["data"], {"slot_minutes": 30})
        self.assertEqual(self.client.patch(url, {"data": {"slot_minutes": 0}}, format="json").status_code, 400)
        self.assertEqual(self.client.get(f"{ADMIN}/working_hours/{preset['id']}/").status_code, 404)


class WebsiteDesignLockTests(TestCase):
    """While the website builder is parked, website designs are refused."""

    def setUp(self):
        cache.clear()
        self.root = make_user(is_superuser=True, is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(self.root)

    def test_designs_are_locked_but_other_presets_work(self):
        self.assertEqual(self.client.get(f"{ADMIN}/website_layout/").status_code, 403)
        res = self.client.post(f"{ADMIN}/website_layout/", {"name": "x", "data": {"brandTheme": "minimal"}}, format="json")
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.client.get(f"{OWNER}/website_layout/").status_code, 403)
        self.assertEqual(self.client.get(f"{ADMIN}/working_hours/").status_code, 200)
