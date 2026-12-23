"""Addresses in the order, labels and commas of each language."""
from django.test import SimpleTestCase, TestCase, override_settings
from unittest import mock

from geo.address_format import format_branch_address, format_postal_address, street_segments
from geo.middleware import _language

HOME = {
    "street": "خیابان ولیعصر", "building_number": "12", "unit": "4", "floor": "3", "district": "ونک",
    "city": "تهران", "province": "تهران", "postal_code": "1969833111", "country": "IR",
}
MAP_FA = "۱۲, خیابان ولیعصر, ونک, منطقه ۳ شهر تهران, شهر تهران, بخش مرکزی شهرستان تهران, شهرستان تهران, استان تهران, 19698-33111, ایران"
MAP_EN = "12, Valiasr Street, Vanak, District 3, Tehran, Central District, Tehran County, Tehran Province, 19698-33111, Iran"


class PostalAddressTests(SimpleTestCase):
    def test_persian_goes_from_city_to_unit(self):
        self.assertEqual(
            format_postal_address(HOME, "fa"),
            "تهران، ونک، خیابان ولیعصر، پلاک ۱۲، طبقه ۳، واحد ۴، کد پستی ۱۹۶۹۸۳۳۱۱۱",
        )

    def test_province_shown_when_it_is_not_the_city(self):
        self.assertTrue(format_postal_address({**HOME, "city": "بابل", "province": "مازندران"}, "fa").startswith("مازندران، بابل، "))

    def test_english(self):
        data = {**HOME, "street": "Valiasr Street", "district": "Vanak", "city": "Tehran", "province": "Tehran"}
        self.assertEqual(
            format_postal_address(data, "en"), "12 Valiasr Street, Unit 4, Floor 3, Vanak, Tehran, 1969833111, Iran",
        )

    def test_other_script_is_isolated(self):
        line = format_postal_address({**HOME, "street": "Valiasr St"}, "fa-IR")
        self.assertIn("ونک، \u2068Valiasr St\u2069، پلاک ۱۲", line)

    def test_nothing_said_twice_and_placeholders_left_out(self):
        data = {"street": "خیابان ولیعصر پلاک ۱۲", "building_number": "12", "city": "تهران", "postal_code": "00000", "country": "IR"}
        self.assertEqual(format_postal_address(data, "fa"), "تهران، خیابان ولیعصر پلاک ۱۲")

    def test_foreign_country_is_named(self):
        data = {"street": "x", "city": "دبی", "country": "AE"}
        self.assertTrue(format_postal_address(data, "fa").startswith("امارات"))
        self.assertTrue(format_postal_address({**data, "city": "Dubai"}, "en").endswith("Dubai, United Arab Emirates"))


class BranchAddressTests(SimpleTestCase):
    def shown(self, address, language, line="", city="تهران"):
        return format_branch_address(address=address, line=line, city=city, places=["تهران", "Tehran"], language=language)

    def test_map_server_line_becomes_an_iranian_address(self):
        self.assertEqual(self.shown(MAP_FA, "fa"), "تهران، ونک، خیابان ولیعصر، پلاک ۱۲")

    def test_map_server_line_in_english(self):
        self.assertEqual(self.shown(MAP_EN, "en", city="Tehran"), "12 Valiasr Street, Vanak, Tehran")

    def test_owners_words_keep_their_order(self):
        self.assertEqual(self.shown("سعادت آباد، میدان کاج، پلاک 5", "fa"), "تهران، سعادت آباد، میدان کاج، پلاک ۵")
        self.assertEqual(self.shown("تهران، میدان کاج", "fa"), "تهران، میدان کاج")

    def test_other_script_uses_the_looked_up_line_and_keeps_the_numbers(self):
        self.assertEqual(
            self.shown("Valiasr St, No. 12, Unit 4", "fa", line="ونک، خیابان ولیعصر"),
            "تهران، ونک، خیابان ولیعصر، پلاک ۱۲، واحد ۴",
        )

    def test_without_a_line_the_owners_words_stay_isolated(self):
        self.assertEqual(self.shown("Valiasr St", "fa"), "تهران، \u2068Valiasr St\u2069")

    def test_empty(self):
        self.assertEqual(self.shown("", "fa", city=""), "")
        self.assertEqual(street_segments(None, places=[]), [])


FOUND_FA = {"country": "IR", "city_id": None, "street": "خیابان ولیعصر", "district": "ونک", "building_number": "", "formatted_address": ""}


@override_settings(BRANCH_ADDRESS_LOOKUPS=True, CITY_AREA_LOOKUPS=False)
class BranchLineTests(TestCase):
    def setUp(self):
        from tenants.tests.test_branch_service_area import make_branch, make_tenant

        self.branch = make_branch(make_tenant())
        self.branch.address, self.branch.city = "Valiasr St, No. 12", "تهران"
        self.branch.latitude, self.branch.longitude = "35.757000", "51.410000"

    def save(self, found, **kwargs):
        with mock.patch("addresses.domain.geocoder.reverse.reverse_geocode", return_value=found) as lookup:
            with self.captureOnCommitCallbacks(execute=True):
                self.branch.save(**kwargs)
        self.branch.refresh_from_db()
        return lookup

    def shown(self, language):
        from tenants.services.branch_address import display_address

        return display_address(self.branch, language)

    def test_saving_looks_the_other_language_up_once(self):
        self.assertEqual(self.save(FOUND_FA).call_args[0][2], "fa")
        self.assertEqual(self.shown("fa"), "تهران، ونک، خیابان ولیعصر، پلاک ۱۲")
        self.assertIn("Valiasr St, No. 12", self.shown("en"))
        self.assertEqual(self.branch.address, "Valiasr St, No. 12")  # the owner's text is untouched
        self.save(FOUND_FA).assert_not_called()

    def test_old_line_is_not_shown_for_a_new_address(self):
        self.save(FOUND_FA)
        self.branch.address = "Azadi St"
        self.assertNotIn("ولیعصر", self.shown("fa"))

    def test_map_server_down_is_tried_again_later(self):
        from tenants.services.branch_address import fill_due_lines, needs_line

        self.save({"country": ""})
        self.assertTrue(needs_line(self.branch))
        with mock.patch("addresses.domain.geocoder.reverse.reverse_geocode", return_value=FOUND_FA):
            self.assertEqual(fill_due_lines(), 1)

    def test_api_gives_both_the_own_text_and_the_shown_one(self):
        from tenants.api.serializers.response.tenant_response import BranchLocationResponseSerializer
        from tenants.dto import BranchDTO, BranchDiscoverDTO

        self.save(FOUND_FA)
        token = _language.set("fa")
        try:
            for obj in (self.branch, BranchDTO.from_model(self.branch), BranchDiscoverDTO.from_model(self.branch)):
                data = BranchLocationResponseSerializer(obj).data if not isinstance(obj, BranchDiscoverDTO) else None
                if data is None:
                    from tenants.api.serializers.response.discover_response import DiscoverBranchLocationResponseSerializer

                    data = DiscoverBranchLocationResponseSerializer(obj).data
                self.assertEqual(data["address"], "Valiasr St, No. 12")
                self.assertEqual(data["displayAddress"], "تهران، ونک، خیابان ولیعصر، پلاک ۱۲")
        finally:
            _language.reset(token)
