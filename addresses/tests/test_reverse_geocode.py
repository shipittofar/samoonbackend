"""POST /api/users/addresses/reverse-geocode/ — map point -> city / area."""
import json
from unittest import mock
import urllib.error

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from addresses.domain.geocoder.reverse import parse_nominatim, reverse_geocode

URL = "/api/users/addresses/reverse-geocode/"

NOMINATIM = {
    "display_name": "خیابان ولیعصر، ونک، تهران، ایران",
    "address": {
        "road": "خیابان ولیعصر",
        "suburb": "ونک",
        "city": "تهران",
        "state": "استان تهران",
        "postcode": "1969",
        "country_code": "ir",
    },
}


class FakeResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def read(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "revgeo-tests"}}


@override_settings(CACHES=LOCMEM, GEOCODER_REVERSE_URL="https://geo.example/reverse")
class ReverseGeocodeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def test_parse(self):
        r = parse_nominatim(NOMINATIM, 35.75, 51.41)
        self.assertEqual((r["city"], r["district"], r["street"], r["country"]), ("تهران", "ونک", "خیابان ولیعصر", "IR"))
        self.assertEqual(parse_nominatim({"address": {"town": "Karaj"}}, 1, 2)["city"], "Karaj")

    def test_visitor_gets_city_and_result_is_cached(self):
        with mock.patch("urllib.request.urlopen", return_value=FakeResponse(NOMINATIM)) as urlopen:
            res = self.client.post(URL, {"latitude": 35.757, "longitude": 51.41}, format="json", HTTP_ACCEPT_LANGUAGE="fa")
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json()["city"], "تهران")
            self.assertEqual(res.json()["district"], "ونک")
            self.client.post(URL, {"latitude": 35.75701, "longitude": 51.41001}, format="json", HTTP_ACCEPT_LANGUAGE="fa")
            self.assertEqual(urlopen.call_count, 1)  # same ~11 m cell: served from cache
        sent = urlopen.call_args[0][0]
        self.assertIn("lat=35.757000", sent.full_url)
        self.assertTrue(sent.get_header("User-agent"))

    def test_service_down_gives_empty_fields_not_an_error(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            res = self.client.post(URL, {"latitude": 35.7, "longitude": 51.4}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["city"], "")

    def test_bad_coordinates_rejected(self):
        res = self.client.post(URL, {"latitude": 200, "longitude": 51.4}, format="json")
        self.assertEqual(res.status_code, 400)

    @override_settings(GEOCODER_REVERSE_URL="")
    def test_turned_off(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            self.assertEqual(reverse_geocode(35.7, 51.4)["city"], "")
        urlopen.assert_not_called()
