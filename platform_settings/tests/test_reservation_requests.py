"""Suggested special requests: superusers keep the list, guests read it."""
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import make_user
from platform_settings.models import PlatformSetting, PlatformSettingChange
from platform_settings.services.reservation_requests import DEFAULT_PRESETS, KEY

URL = "/api/platform/reservation-requests/"


class ReservationRequestPresetsTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.root = make_user(is_superuser=True, is_staff=True)

    def test_built_in_list_until_saved(self):
        res = self.client.get(URL, HTTP_AUTHORIZATION="Bearer stale-token")
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.data["customized"])
        self.assertEqual(len(res.data["presets"]), len(DEFAULT_PRESETS))
        self.assertTrue(all(p["enabled"] for p in res.data["presets"]))

    def test_superuser_saves_cleaned_list(self):
        self.client.force_authenticate(self.root)
        res = self.client.put(URL, {"presets": [
            {"id": "Window Seat!", "text": {"fa": "  میز   کنار پنجره ", "en": "Window", "de": "Fenster"}},
            {"id": "window-seat", "text": "تولد", "enabled": False, "tags": ["occasion", " "]},
            {"text": {"fa": ""}},
            "nonsense",
        ]}, format="json")
        self.assertEqual(res.status_code, 200)
        presets = res.data["presets"]
        self.assertEqual([p["id"] for p in presets], ["window-seat", "window-seat-2"])
        self.assertEqual(presets[0]["text"], {"fa": "میز کنار پنجره", "en": "Window"})
        self.assertEqual(presets[1], {"id": "window-seat-2", "text": {"fa": "تولد"}, "enabled": False, "tags": ["occasion"]})
        self.assertEqual(PlatformSetting.objects.get(key=KEY).value["presets"], presets)
        self.assertEqual(PlatformSettingChange.objects.filter(key=KEY).count(), 1)

        self.client.force_authenticate(None)
        res = self.client.get(URL)
        self.assertTrue(res.data["customized"])
        self.assertEqual(len(res.data["presets"]), 2)

    def test_too_many_refused(self):
        self.client.force_authenticate(self.root)
        res = self.client.put(URL, {"presets": [{"text": f"{i}"} for i in range(41)]}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_only_superusers_change_it(self):
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.put(URL, {"presets": []}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(URL).status_code, 403)

    def test_reset_returns_built_in(self):
        self.client.force_authenticate(self.root)
        self.client.put(URL, {"presets": [{"text": "x"}]}, format="json")
        res = self.client.delete(URL)
        self.assertFalse(res.data["customized"])
        self.assertFalse(PlatformSetting.objects.filter(key=KEY).exists())
