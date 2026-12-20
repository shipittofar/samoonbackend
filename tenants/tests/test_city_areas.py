"""A branch's service area is its whole city unless the owner edits it.

tenants.services.city_areas, tenants.models.CityArea, the public border
endpoint, the "city" service-area shape and delivery checks that follow it.
"""
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from addresses.domain.geospatial import GeoPoint
from addresses.services.delivery_zone_service import DeliveryZoneService
from tenants.models import Branch, CityArea, CityAreaStatus
from tenants.service_area import ServiceAreaError, validate_service_area
from tenants.services import city_areas
from tenants.services.city_areas import area_contains, city_key, fetch_city_area, point_in_polygon
from tenants.tests.test_branch_service_area import make_branch, make_tenant

# A square around central Tehran (lat 35.6–35.8, lng 51.2–51.6).
BORDER = [{"lat": 35.6, "lng": 51.2}, {"lat": 35.8, "lng": 51.2}, {"lat": 35.8, "lng": 51.6}, {"lat": 35.6, "lng": 51.6}]
INSIDE = (35.7, 51.4)
OUTSIDE = (36.5, 52.5)
EAST_PART = [{"lat": 35.6, "lng": 51.5}, {"lat": 35.8, "lng": 51.5}, {"lat": 35.8, "lng": 51.6}, {"lat": 35.6, "lng": 51.6}]
NEAR_OUTSIDE = [{"lat": 35.8, "lng": 51.3}, {"lat": 35.9, "lng": 51.3}, {"lat": 35.9, "lng": 51.4}, {"lat": 35.8, "lng": 51.4}]


class KeyAndGeometryTests(SimpleTestCase):
    def test_same_city_same_key(self):
        self.assertEqual(city_key("  Tehran "), city_key("tehran"))
        self.assertEqual(city_key("خرم‌آباد"), city_key("خرم آباد"))
        self.assertEqual(city_key("كرج"), city_key("کرج"))

    def test_point_in_polygon(self):
        self.assertTrue(point_in_polygon(*INSIDE, BORDER))
        self.assertFalse(point_in_polygon(*OUTSIDE, BORDER))
        self.assertFalse(point_in_polygon(*INSIDE, BORDER[:2]))


class CityShapeValidationTests(SimpleTestCase):
    def test_parts_are_cleaned(self):
        result = validate_service_area({"mode": "delivery", "shape": {"type": "city", "add": [NEAR_OUTSIDE], "remove": [], "x": 1}})
        self.assertEqual(result["shape"], {"type": "city", "add": [NEAR_OUTSIDE]})

    def test_whole_city_needs_no_parts(self):
        self.assertEqual(validate_service_area({"mode": "visit_only", "shape": {"type": "city"}})["shape"], {"type": "city"})

    def test_bad_parts_rejected(self):
        for shape in (
            {"type": "city", "add": [BORDER[:2]]},
            {"type": "city", "remove": "x"},
            {"type": "city", "add": [BORDER] * 21},
            {"type": "city", "add": [[{"lat": 0, "lng": 0}] * 3]},
        ):
            with self.assertRaises(ServiceAreaError, msg=shape):
                validate_service_area({"mode": "delivery", "shape": shape})


@override_settings(CITY_AREA_LOOKUPS=True)
class BranchLinkTests(TestCase):
    def setUp(self):
        cache.clear()
        self.tenant = make_tenant()

    def test_branches_in_one_city_share_a_border_and_a_lookup(self):
        with mock.patch.object(city_areas, "queue_fetch") as queued:
            a = make_branch(self.tenant, city="Tehran", country="Iran")
            b = make_branch(self.tenant, city=" tehran ", country="Iran")
        self.assertIsNotNone(a.city_area_id)
        self.assertEqual(a.city_area_id, b.city_area_id)
        self.assertEqual(a.city_area.country_code, "IR")
        self.assertEqual(CityArea.objects.count(), 1)
        self.assertEqual(queued.call_count, 2)  # still pending: each save asks once

    def test_changing_city_moves_the_link(self):
        with mock.patch.object(city_areas, "queue_fetch"):
            branch = make_branch(self.tenant, city="Tehran", country="Iran")
            first = branch.city_area_id
            branch.city = "Karaj"
            branch.save(update_fields=["city"])
        branch.refresh_from_db()
        self.assertNotEqual(branch.city_area_id, first)
        self.assertEqual(branch.city_area.name, "Karaj")

    def test_no_city_no_border_and_unrelated_saves_skip(self):
        with mock.patch.object(city_areas, "queue_fetch") as queued:
            branch = make_branch(self.tenant, city="")
            self.assertIsNone(branch.city_area_id)
            branch.name = "Renamed"
            branch.save(update_fields=["name"])
        queued.assert_not_called()

    def test_ready_border_is_not_fetched_again(self):
        CityArea.objects.create(country_code="IR", key="tehran", name="Tehran", points=BORDER, status=CityAreaStatus.READY)
        with mock.patch.object(city_areas, "queue_fetch") as queued:
            make_branch(self.tenant, city="Tehran", country="Iran")
        queued.assert_not_called()

    def test_lookup_is_queued_after_commit(self):
        with mock.patch("tenants.tasks.fetch_city_area_task.delay") as delay:
            with self.captureOnCommitCallbacks(execute=True):
                branch = make_branch(self.tenant, city="Shiraz", country="Iran")
        delay.assert_called_once_with(branch.city_area_id)


class FetchTests(TestCase):
    def area(self):
        return CityArea.objects.create(country_code="IR", key="tehran", name="Tehran")

    def test_ready_missing_failed(self):
        area = self.area()
        with mock.patch("tenants.services.city_areas.lookup_city_border", return_value=BORDER):
            self.assertEqual(fetch_city_area(area).status, CityAreaStatus.READY)
        self.assertEqual(area.points, BORDER)
        with mock.patch("tenants.services.city_areas.lookup_city_border", return_value=None):
            self.assertEqual(fetch_city_area(area).status, CityAreaStatus.MISSING)
        from tenants.city_boundaries import CityBoundaryError
        with mock.patch("tenants.services.city_areas.lookup_city_border", side_effect=CityBoundaryError("down")):
            self.assertEqual(fetch_city_area(area).status, CityAreaStatus.FAILED)
        self.assertEqual(area.attempts, 3)

    def test_retry_sweep_fetches_pending_only(self):
        pending = self.area()
        CityArea.objects.create(country_code="IR", key="karaj", name="Karaj", status=CityAreaStatus.MISSING)
        with mock.patch("tenants.services.city_areas.lookup_city_border", return_value=BORDER) as lookup, \
                mock.patch("tenants.services.city_areas.time.sleep"):
            self.assertEqual(city_areas.retry_due_city_areas(), 1)
        lookup.assert_called_once_with("Tehran", "IR")
        pending.refresh_from_db()
        self.assertEqual(pending.status, CityAreaStatus.READY)


@override_settings(CITY_AREA_LOOKUPS=False)
class AreaContainsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.tenant = make_tenant()
        self.border = CityArea.objects.create(country_code="IR", key="tehran", name="Tehran", points=BORDER, status=CityAreaStatus.READY)

    def branch(self, **kw):
        return make_branch(self.tenant, city="Tehran", country="Iran", **kw)

    def test_whole_city_by_default(self):
        b = self.branch()
        self.assertTrue(area_contains(b, *INSIDE))
        self.assertFalse(area_contains(b, *OUTSIDE))

    def test_unknown_until_the_border_is_ready(self):
        self.border.status = CityAreaStatus.PENDING
        self.border.save()
        self.assertIsNone(area_contains(self.branch(), *INSIDE))

    def test_parts_added_and_taken_away(self):
        b = self.branch(service_area={"mode": "delivery", "shape": {"type": "city", "add": [NEAR_OUTSIDE], "remove": [EAST_PART]}})
        self.assertTrue(area_contains(b, 35.85, 51.35))   # added part, outside the city
        self.assertFalse(area_contains(b, 35.7, 51.55))   # taken-away part of the city
        self.assertTrue(area_contains(b, *INSIDE))

    def test_older_circle_still_counts(self):
        b = self.branch(service_area={"mode": "delivery", "shape": {"type": "circle", "radiusKm": 1}})
        self.assertTrue(area_contains(b, 35.7576, 51.4098))
        self.assertFalse(area_contains(b, *INSIDE))


@override_settings(CITY_AREA_LOOKUPS=False)
class DeliveryFollowsAreaTests(TestCase):
    def setUp(self):
        cache.clear()
        CityArea.objects.create(country_code="IR", key="tehran", name="Tehran", points=BORDER, status=CityAreaStatus.READY)
        self.branch = make_branch(make_tenant(), city="Tehran", country="Iran", delivery_enabled=True, delivery_radius_km=Decimal("1"))
        self.branch = Branch.objects.select_related("tenant", "city_area").get(id=self.branch.id)

    def resolve(self, lat, lng):
        with mock.patch("addresses.services.delivery_zone_service.tenant_is_operationally_available", return_value=True):
            return DeliveryZoneService().resolve(branch=self.branch, destination=GeoPoint(lat, lng))

    def test_city_decides_not_the_old_radius(self):
        self.assertTrue(self.resolve(35.62, 51.25).serviceable)   # 15+ km away, still in the city
        outside = self.resolve(*OUTSIDE)
        self.assertFalse(outside.serviceable)
        self.assertIn("delivery area", outside.reason)

    def test_radius_until_the_border_is_known(self):
        self.branch.city_area.status = CityAreaStatus.PENDING
        self.branch.city_area.save()
        self.assertFalse(self.resolve(35.62, 51.25).serviceable)


class PublicBordersTests(TestCase):
    def test_only_ready_borders_by_id(self):
        ready = CityArea.objects.create(country_code="IR", key="tehran", name="Tehran", points=BORDER, status=CityAreaStatus.READY)
        pending = CityArea.objects.create(country_code="IR", key="karaj", name="Karaj")
        response = APIClient().get("/api/public/city-areas/", {"ids": f"{ready.id},{pending.id},x,{ready.id}"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"], [{"id": ready.id, "name": "Tehran", "points": BORDER}])
        self.assertIn("max-age", response["Cache-Control"])
        self.assertEqual(APIClient().get("/api/public/city-areas/").json()["results"], [])
