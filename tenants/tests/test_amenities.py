"""Branch amenities: superuser list, per-type public list, names in the viewer's language."""
import importlib
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import make_user
from tenants import amenities as service
from tenants.api.serializers.request.tenant_request import BranchCreateSerializer
from tenants.api.serializers.response.discover_response import DiscoverBranchResponseSerializer
from tenants.models import Amenity

ADMIN = "/api/superadmin/amenities/"
PUBLIC = "/api/branches/amenities/"


class AmenityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user(is_superuser=True, is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(self.root)

    def test_seeded_from_the_old_list(self):
        keys = list(Amenity.objects.values_list("key", flat=True))
        self.assertEqual(keys, ["wifi", "parking", "outdoor_seating", "accessible", "pet_friendly", "family_area"])
        for amenity in Amenity.objects.all():
            self.assertEqual(service.missing_languages(amenity.names), [], amenity.key)

    def test_only_superusers(self):
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.get(ADMIN).status_code, 403)
        self.assertEqual(self.client.post(ADMIN, {}, format="json").status_code, 403)

    def test_create_edit_reorder_delete(self):
        res = self.client.post(ADMIN, {
            "key": "showers", "business_types": ["gym"], "names": {"en": "Showers", "fa": " دوش "},
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        body = res.json()
        self.assertEqual(body["names"], {"en": "Showers", "fa": "دوش"})
        self.assertEqual(body["missing"], ["ar"])
        self.assertEqual(body["sort_order"], 6)

        dup = self.client.post(ADMIN, {"key": "showers", "business_types": ["gym"], "names": {"en": "x"}},
                               format="json")
        self.assertEqual(dup.status_code, 400)
        bad = self.client.post(ADMIN, {"key": "x", "business_types": ["spaceship"], "names": {"en": "x"}},
                               format="json")
        self.assertEqual(bad.status_code, 400)
        empty = self.client.post(ADMIN, {"key": "y", "business_types": ["gym"], "names": {}}, format="json")
        self.assertEqual(empty.status_code, 400)

        res = self.client.patch(f"{ADMIN}{body['id']}/", {"is_active": False, "names": {"en": "Showers", "ar": "دش"}},
                                format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertFalse(res.json()["is_active"])
        self.assertEqual(res.json()["names"], {"en": "Showers", "ar": "دش"})

        ids = [a["id"] for a in self.client.get(ADMIN).json()]
        res = self.client.post(f"{ADMIN}reorder/", {"ids": [ids[-1], ids[0]]}, format="json")
        self.assertEqual([a["id"] for a in res.json()][:2], [ids[-1], ids[0]])

        self.assertEqual(self.client.delete(f"{ADMIN}{body['id']}/").status_code, 204)
        self.assertFalse(Amenity.objects.filter(key="showers").exists())

    def test_public_list_by_type_and_language(self):
        Amenity.objects.create(key="showers", business_types=["gym"], names={"fa": "دوش", "en": "Showers"})
        Amenity.objects.create(key="sauna", business_types=["gym"], names={"en": "Sauna"}, is_active=False)
        anon = APIClient()
        gym = anon.get(PUBLIC, {"business_types": "gym"}, HTTP_ACCEPT_LANGUAGE="en-US,en;q=0.9").json()
        keys = [a["key"] for a in gym]
        self.assertIn("showers", keys)
        self.assertIn("wifi", keys)
        self.assertNotIn("outdoor_seating", keys)
        self.assertNotIn("sauna", keys)
        self.assertEqual(next(a for a in gym if a["key"] == "showers")["name"], "Showers")

        fa = anon.get(PUBLIC, {"business_types": "gym"}).json()
        self.assertEqual(next(a for a in fa if a["key"] == "wifi")["name"], "وای‌فای")
        # Arabic missing → falls back to Persian.
        ar = anon.get(PUBLIC, {"business_types": "gym"}, HTTP_ACCEPT_LANGUAGE="ar").json()
        self.assertEqual(next(a for a in ar if a["key"] == "showers")["name"], "دوش")

        every = [a["key"] for a in anon.get(PUBLIC, {"include_inactive": "1"}).json()]
        self.assertIn("sauna", every)
        self.assertIn("outdoor_seating", every)

        cafe = [a["key"] for a in anon.get(PUBLIC, {"business_types": "cafe,clinic"}).json()]
        self.assertIn("outdoor_seating", cafe)

    def test_branch_values_become_keys_and_unknown_ones_stay(self):
        self.assertEqual(service.normalize(["WiFi", "wifi", "Outdoor Seating", "پارکینگ", "Rooftop", " "]),
                         ["wifi", "outdoor_seating", "parking", "Rooftop"])
        body = BranchCreateSerializer()
        self.assertEqual(body.validate_amenities(["Pet Friendly"]), ["pet_friendly"])

    def test_responses_name_amenities_in_the_request_language(self):
        branch = SimpleNamespace(amenities=["wifi", "Parking", "Rooftop"])
        from geo import middleware

        token = middleware._language.set("en")
        try:
            items = DiscoverBranchResponseSerializer().get_amenityItems(branch)
        finally:
            middleware._language.reset(token)
        self.assertEqual(items, [
            {"key": "wifi", "name": "Wi-Fi", "icon": "wifi"},
            {"key": "parking", "name": "Parking", "icon": "parking"},
            {"key": "Rooftop", "name": "Rooftop", "icon": ""},
        ])
        self.assertEqual(service.items(["wifi"], "ar")[0]["name"], "واي فاي")

    def test_ai_fills_only_missing_languages(self):
        amenity = Amenity.objects.create(key="showers", business_types=["gym"], names={"en": "Showers"})
        answer = SimpleNamespace(result=SimpleNamespace(data={"entries": [
            {"key": "showers", "fa": "دوش", "en": "Shower room", "ar": "دش"},
        ]}))
        with mock.patch("ai.router.run", return_value=answer) as run, \
                mock.patch("tenants.amenities._country", return_value="IR"):
            res = self.client.post(f"{ADMIN}translate/", {}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["translated"], 1)
        self.assertEqual(run.call_count, 1)
        self.assertIn('"key": "showers"', run.call_args.kwargs["text"])
        self.assertNotIn('"key": "wifi"', run.call_args.kwargs["text"])
        amenity.refresh_from_db()
        self.assertEqual(amenity.names, {"en": "Showers", "fa": "دوش", "ar": "دش"})

    def test_ai_unavailable(self):
        Amenity.objects.create(key="showers", business_types=["gym"], names={"en": "Showers"})
        from ai.router import NoProviderAnswered

        with mock.patch("ai.router.run", side_effect=NoProviderAnswered(
                "no_provider", "No AI provider.", provider_side=True, attempts=[])):
            res = self.client.post(f"{ADMIN}translate/", {}, format="json")
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.json()["code"], "no_provider")


class SeedMigrationTests(TestCase):
    def test_maps_known_strings_and_keeps_unknown(self):
        from django.apps import apps

        from tenants.models import Branch, Owner, Tenant

        tenant = Tenant.objects.create(owner=Owner.objects.create(user=make_user()), name="T")
        branch = Branch.objects.create(tenant=tenant, name="B",
                                       amenities=["WiFi", "Outdoor Seating", "Rooftop", "wifi"])
        module = importlib.import_module("tenants.migrations.0034_seed_amenities")
        module.forwards(apps, None)
        branch.refresh_from_db()
        self.assertEqual(branch.amenities, ["wifi", "outdoor_seating", "Rooftop"])
        self.assertEqual(Amenity.objects.count(), 6)
