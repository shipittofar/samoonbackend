"""City/region borders for branch service areas (tenants.city_boundaries)."""
import json
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient

from tenants.city_boundaries import MAX_POINTS, search_city_boundaries, simplify_ring
from tenants.service_area import ServiceAreaError, validate_service_area

URL = "/api/branches/city-boundaries/"


def _circle_ring(n):
    import math
    ring = [[51.4 + 0.2 * math.cos(2 * math.pi * i / n), 35.7 + 0.15 * math.sin(2 * math.pi * i / n)] for i in range(n)]
    return ring + [ring[0]]


def _nominatim_item(**over):
    item = {
        "osm_type": "relation", "osm_id": 1, "class": "boundary", "type": "administrative",
        "name": "تهران", "display_name": "تهران، استان تهران، ایران",
        "geojson": {"type": "Polygon", "coordinates": [_circle_ring(2000)]},
    }
    item.update(over)
    return item


class _Resp:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class SimplifyTests(SimpleTestCase):
    def test_long_border_is_cut_to_the_limit(self):
        out = simplify_ring(_circle_ring(5000))
        self.assertLessEqual(len(out), MAX_POINTS)
        self.assertGreater(len(out), 20)

    def test_short_ring_only_loses_closing_point(self):
        ring = [[1, 1], [2, 1], [2, 2], [1, 1]]
        self.assertEqual(simplify_ring(ring), [[1, 1], [2, 1], [2, 2]])


class NamedPolygonTests(SimpleTestCase):
    def area(self, **shape):
        pts = [{"lat": 35.7, "lng": 51.3}, {"lat": 35.8, "lng": 51.4}, {"lat": 35.6, "lng": 51.5}]
        return {"mode": "delivery", "shape": {"type": "polygon", "points": pts, **shape}}

    def test_name_is_kept_and_tidied(self):
        result = validate_service_area(self.area(name="  تهران   بزرگ "))
        self.assertEqual(result["shape"]["name"], "تهران بزرگ")

    def test_blank_name_dropped(self):
        self.assertNotIn("name", validate_service_area(self.area(name="  "))["shape"])

    def test_bad_name_rejected(self):
        with self.assertRaises(ServiceAreaError):
            validate_service_area(self.area(name=5))
        with self.assertRaises(ServiceAreaError):
            validate_service_area(self.area(name="x" * 121))

    def test_city_sized_polygon_allowed(self):
        pts = [{"lat": 35.7 + 0.1 * (i % 7) / 7, "lng": 51.3 + i / 1000} for i in range(MAX_POINTS)]
        validate_service_area({"mode": "delivery", "shape": {"type": "polygon", "points": pts}})


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class SearchTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_results_are_simplified_named_and_cached(self):
        payload = [
            _nominatim_item(),
            _nominatim_item(osm_id=2, **{"class": "highway"}),  # a street, not a place
            _nominatim_item(osm_id=3, geojson={"type": "Point", "coordinates": [51, 35]}),
        ]
        with mock.patch("tenants.city_boundaries.urllib.request.urlopen", return_value=_Resp(payload)) as urlopen:
            first = search_city_boundaries("تهران", "fa")
            second = search_city_boundaries("  تهران ", "fa-IR")
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(first, second)
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["name"], "تهران")
        self.assertLessEqual(len(first[0]["points"]), MAX_POINTS)
        self.assertEqual(set(first[0]["points"][0]), {"lat", "lng"})

    def test_multipolygon_keeps_the_biggest_part(self):
        small = [[50, 35], [50.01, 35], [50.01, 35.01], [50, 35]]
        payload = [_nominatim_item(geojson={"type": "MultiPolygon", "coordinates": [[small], [_circle_ring(50)]]})]
        with mock.patch("tenants.city_boundaries.urllib.request.urlopen", return_value=_Resp(payload)):
            result = search_city_boundaries("tehran", "en")
        self.assertGreater(len(result[0]["points"]), 4)

    def test_short_query_skips_the_server(self):
        with mock.patch("tenants.city_boundaries.urllib.request.urlopen") as urlopen:
            self.assertEqual(search_city_boundaries("t"), [])
        urlopen.assert_not_called()


@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class ViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def test_open_to_visitors_and_limited_to_a_country(self):
        with mock.patch("tenants.city_boundaries.urllib.request.urlopen", return_value=_Resp([_nominatim_item()])) as urlopen:
            response = self.client.get(URL, {"q": "tehran", "country": "IR"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("countrycodes=ir", urlopen.call_args[0][0].full_url)

    def test_returns_results_and_503_when_server_down(self):
        from tenants.tests.test_branch_service_area import make_user
        user = make_user()
        self.client.force_authenticate(user)
        with mock.patch("tenants.city_boundaries.urllib.request.urlopen", return_value=_Resp([_nominatim_item()])):
            ok = self.client.get(URL, {"q": "tehran", "lang": "fa"})
        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.assertEqual(ok.json()["results"][0]["name"], "تهران")
        with mock.patch("tenants.city_boundaries.urllib.request.urlopen", side_effect=OSError("down")):
            down = self.client.get(URL, {"q": "shiraz"})
        self.assertEqual(down.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)


class LookupCityBorderTests(SimpleTestCase):
    def test_structured_search_with_country(self):
        from tenants.city_boundaries import BRANCH_BORDER_POINTS, lookup_city_border
        with mock.patch("tenants.city_boundaries.urllib.request.urlopen", return_value=_Resp([_nominatim_item()])) as urlopen:
            points = lookup_city_border("Tehran", "IR")
        url = urlopen.call_args[0][0].full_url
        self.assertIn("city=Tehran", url)
        self.assertIn("countrycodes=ir", url)
        self.assertLessEqual(len(points), BRANCH_BORDER_POINTS)

    def test_falls_back_to_free_text_then_none(self):
        from tenants.city_boundaries import lookup_city_border
        responses = [_Resp([]), _Resp([_nominatim_item()])]
        with mock.patch("tenants.city_boundaries.urllib.request.urlopen", side_effect=responses):
            self.assertTrue(lookup_city_border("Pardis", "IR"))
        with mock.patch("tenants.city_boundaries.urllib.request.urlopen", side_effect=[_Resp([]), _Resp([])]):
            self.assertIsNone(lookup_city_border("Nowhere", "IR"))
