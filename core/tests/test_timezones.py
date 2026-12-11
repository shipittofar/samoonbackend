from datetime import date
from types import SimpleNamespace

from django.test import SimpleTestCase, override_settings

from core.utils.timezones import (
    branch_zone,
    branch_zone_name,
    format_day,
    gregorian_to_jalali,
    localize_when,
)


class BranchZoneTests(SimpleTestCase):
    def test_own_zone(self):
        self.assertEqual(branch_zone_name(SimpleNamespace(time_zone="Europe/London")), "Europe/London")

    @override_settings(BUSINESS_TIME_ZONE="Asia/Tehran")
    def test_utc_missing_or_unknown_means_platform_zone(self):
        for value in ("UTC", "", None, "Mars/Base"):
            self.assertEqual(branch_zone(SimpleNamespace(time_zone=value)).key, "Asia/Tehran", value)
        self.assertEqual(branch_zone(object()).key, "Asia/Tehran")

    @override_settings(BUSINESS_TIME_ZONE="Asia/Dubai")
    def test_platform_zone_follows_settings(self):
        self.assertEqual(branch_zone_name(SimpleNamespace(time_zone="UTC")), "Asia/Dubai")


class PersianCalendarTests(SimpleTestCase):
    def test_known_days(self):
        self.assertEqual(gregorian_to_jalali(2026, 12, 11), (1405, 9, 20))
        self.assertEqual(gregorian_to_jalali(2026, 3, 21), (1405, 1, 1))  # Nowruz
        self.assertEqual(gregorian_to_jalali(2026, 3, 20), (1404, 12, 29))
        self.assertEqual(gregorian_to_jalali(2025, 3, 20), (1403, 12, 30))  # leap Esfand
        self.assertEqual(gregorian_to_jalali(2000, 1, 1), (1378, 10, 11))

    def test_format_day_per_language(self):
        day = date(2026, 12, 11)
        self.assertEqual(format_day(day, "fa"), "۲۰ آذر ۱۴۰۵")
        self.assertEqual(format_day(day, "en"), "Dec 11, 2026")
        self.assertEqual(format_day(day, "ar"), "11 ديسمبر 2026")


class LocalizeWhenTests(SimpleTestCase):
    def test_day_and_time(self):
        self.assertEqual(localize_when("2026-12-11 19:30", "fa"), "۲۰ آذر ۱۴۰۵، ۱۹:۳۰")
        self.assertEqual(localize_when("2026-12-11 19:30", "en"), "Dec 11, 2026, 19:30")
        self.assertEqual(localize_when("2026-12-11 19:30", "ar"), "11 ديسمبر 2026، 19:30")

    def test_day_only_and_clock_only(self):
        self.assertEqual(localize_when("2026-12-11", "fa"), "۲۰ آذر ۱۴۰۵")
        self.assertEqual(localize_when("19:30", "fa"), "۱۹:۳۰")
        self.assertEqual(localize_when("7:05", "en"), "07:05")

    def test_other_text_is_left_alone(self):
        self.assertEqual(localize_when("soon", "fa"), "soon")
        self.assertEqual(localize_when("2026-13-40 10:00", "fa"), "2026-13-40 10:00")

