from django.test import SimpleTestCase

from notifications import catalog


class NotificationTextTests(SimpleTestCase):
    def test_reservation_text_uses_the_reader_calendar(self):
        data = {"customer": "Sara", "party_size": 2, "branch": "Tajrish", "when": "2026-12-11 19:30"}
        _, fa = catalog.render("reservation_created", data, "fa")
        _, en = catalog.render("reservation_created", data, "en")
        self.assertIn("۲۰ آذر ۱۴۰۵، ۱۹:۳۰", fa)
        self.assertNotIn("2026-12-11", fa)
        self.assertIn("Dec 11, 2026, 19:30", en)
