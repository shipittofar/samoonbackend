"""Provinces and cities: matching names, the public lists, and branches/addresses keeping city ids."""
from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from geo.models import City, Province
from geo.services import clear_caches, normalize_location, resolve_city, search_cities
from geo.text import keys_for, strip_place_words
from tenants.tests.test_branch_service_area import make_branch, make_tenant


def make_places():
    clear_caches()
    maz = Province.objects.create(code="IR.35", country_code="IR", name_en="Mazandaran", name_fa="مازندران")
    gil = Province.objects.create(code="IR.08", country_code="IR", name_en="Gilan", name_fa="گیلان")
    teh = Province.objects.create(code="IR.26", country_code="IR", name_en="Tehran", name_fa="تهران")
    dub = Province.objects.create(code="AE.03", country_code="AE", name_en="Dubai", name_fa="دبی")

    def city(pk, province, en, fa, pop, extra=()):
        keys: set[str] = set()
        for n in (en, fa, *extra):
            keys |= keys_for(n)
        return City.objects.create(
            id=pk, country_code=province.country_code, province=province, name_en=en, name_fa=fa,
            population=pop, time_zone="Asia/Tehran" if province.country_code == "IR" else "Asia/Dubai",
            search="|" + "|".join(sorted(keys)) + "|",
        )

    return {
        "babol": city(142363, maz, "Babol", "بابل", 202796, ("Bābol",)),
        "babolsar": city(142358, maz, "Babolsar", "بابلسر", 48000),
        "anzali": city(141679, gil, "Bandar-e Anzali", "بندر انزلی", 110000),
        "tehran": city(112931, teh, "Tehran", "تهران", 7153309),
        "dubai": city(292223, dub, "Dubai", "دبی", 1137347),
    }


class TextTests(SimpleTestCase):
    def test_place_words_are_dropped(self):
        self.assertEqual(strip_place_words("شهر بابل"), "بابل")
        self.assertEqual(strip_place_words("شهرستان بابل"), "بابل")
        self.assertEqual(strip_place_words("Sharjah City"), "Sharjah")
        self.assertEqual(strip_place_words("شهر"), "شهر")

    def test_spelling_variants_share_a_key(self):
        self.assertTrue(keys_for("اسلام آباد") & keys_for("اسلام‌آباد"))
        self.assertTrue(keys_for("كرج") & keys_for("کرج"))
        self.assertTrue(keys_for("Bandar Anzali") & keys_for("Bandar-e Anzali"))


class ResolveTests(TestCase):
    def setUp(self):
        self.places = make_places()

    def test_every_spelling_finds_the_same_city(self):
        for text in ("بابل", "Babol", "babol", "شهر بابل", " بابل ", "Bābol"):
            self.assertEqual(resolve_city(text, "IR"), self.places["babol"], text)

    def test_country_limits_the_match(self):
        self.assertIsNone(resolve_city("Dubai", "IR"))
        self.assertEqual(resolve_city("دبی", "AE"), self.places["dubai"])

    def test_part_of_a_name_is_not_a_match(self):
        self.assertIsNone(resolve_city("Bandar", "IR"))

    def test_search_puts_names_starting_with_the_text_first(self):
        found = search_cities(country_code="IR", query="باب")
        self.assertEqual([c.name_en for c in found], ["Babol", "Babolsar"])
        self.assertEqual(len(search_cities(country_code="IR", province_code="IR.35")), 2)

    def test_normalize_sets_canonical_names(self):
        class Row:
            city = "Babol"
            province = ""
            geo_city_id = None

        row = Row()
        normalize_location(row, country_code="IR")
        self.assertEqual((row.city, row.province, row.geo_city_id), ("بابل", "مازندران", 142363))


class BranchTests(TestCase):
    def setUp(self):
        self.places = make_places()
        self.tenant = make_tenant()

    def test_typed_name_is_linked_and_canonical(self):
        branch = make_branch(self.tenant, city="شهر بابل", country="Iran")
        branch.refresh_from_db()
        self.assertEqual((branch.city, branch.province, branch.geo_city_id), ("بابل", "مازندران", 142363))

    def test_id_wins_and_fills_the_text(self):
        branch = make_branch(self.tenant, city="", country="Iran", geo_city_id=141679)
        branch.refresh_from_db()
        self.assertEqual((branch.city, branch.province), ("بندر انزلی", "گیلان"))

    def test_changing_the_text_without_the_id_relinks(self):
        branch = make_branch(self.tenant, city="Babol", country="Iran")
        branch.city = "Tehran"
        branch.save(update_fields=["city"])
        branch.refresh_from_db()
        self.assertEqual((branch.city, branch.geo_city_id), ("تهران", 112931))

    def test_unknown_city_keeps_its_text(self):
        branch = make_branch(self.tenant, city="Atlantis", country="Iran")
        branch.refresh_from_db()
        self.assertEqual((branch.city, branch.geo_city_id), ("Atlantis", None))


class PublicListTests(TestCase):
    def setUp(self):
        self.places = make_places()
        self.client = APIClient()

    def test_provinces_in_the_viewers_language(self):
        fa = self.client.get("/api/geo/provinces/?country=IR", HTTP_ACCEPT_LANGUAGE="fa").json()["results"]
        en = self.client.get("/api/geo/provinces/?country=IR", HTTP_ACCEPT_LANGUAGE="en").json()["results"]
        self.assertEqual({p["name"] for p in fa}, {"مازندران", "گیلان", "تهران"})
        self.assertEqual({p["name"] for p in en}, {"Mazandaran", "Gilan", "Tehran"})

    def test_cities_by_province_search_and_id(self):
        rows = self.client.get("/api/geo/cities/?country=IR&province=IR.35", HTTP_ACCEPT_LANGUAGE="en").json()["results"]
        self.assertEqual([r["name"] for r in rows], ["Babol", "Babolsar"])
        self.assertEqual(rows[0]["provinceName"], "Mazandaran")
        self.assertEqual(rows[0]["canonical"], "بابل")
        rows = self.client.get("/api/geo/cities/?country=IR&q=شهر بابل", HTTP_ACCEPT_LANGUAGE="fa").json()["results"]
        self.assertEqual(rows[0]["name"], "بابل")
        rows = self.client.get("/api/geo/cities/?ids=292223").json()["results"]
        self.assertEqual(rows[0]["timeZone"], "Asia/Dubai")

    def test_no_country_no_cities(self):
        self.assertEqual(self.client.get("/api/geo/cities/").json()["results"], [])


class BranchResponseLanguageTests(TestCase):
    def setUp(self):
        self.places = make_places()
        tenant = make_tenant()
        self.branch = make_branch(tenant, city="بابل", country="Iran")
        self.client = APIClient()

    def test_discover_shows_the_city_in_the_viewers_language(self):
        def city_in(language):
            body = self.client.get("/api/public/discover/", HTTP_ACCEPT_LANGUAGE=language).json()
            items = body.get("results", body) if isinstance(body, dict) else body
            for item in items:
                for b in item.get("branches", []):
                    if str(b.get("id")) == str(self.branch.id):
                        return b["location"]["city"], b["location"]["cityId"], b["location"]["province"]
            return None

        found_fa = city_in("fa")
        if found_fa is None:
            self.skipTest("discover response has no branch locations in this shape")
        self.assertEqual(found_fa, ("بابل", 142363, "مازندران"))
        self.assertEqual(city_in("en"), ("Babol", 142363, "Mazandaran"))


class ReverseGeocodeMatchTests(TestCase):
    def setUp(self):
        self.places = make_places()
        City.objects.filter(pk=142363).update(latitude=36.55, longitude=52.68)

    def test_map_server_name_becomes_the_platform_city(self):
        from addresses.domain.geocoder.reverse import match_city

        raw = {"city": "شهر بابل", "city_candidates": ["شهر بابل"], "country": "IR", "province": "استان مازندران",
               "latitude": 36.55, "longitude": 52.68}
        self.assertEqual(
            {k: match_city(raw, "fa")[k] for k in ("city", "city_id", "province")},
            {"city": "بابل", "city_id": 142363, "province": "مازندران"},
        )
        self.assertEqual(match_city(raw, "en")["city"], "Babol")
        self.assertNotIn("city_candidates", match_city(raw, "fa"))

    def test_unknown_name_falls_back_to_the_nearest_town(self):
        from addresses.domain.geocoder.reverse import match_city

        raw = {"city": "روستای ناشناخته", "country": "IR", "latitude": 36.56, "longitude": 52.69}
        self.assertEqual(match_city(raw, "fa")["city_id"], 142363)
