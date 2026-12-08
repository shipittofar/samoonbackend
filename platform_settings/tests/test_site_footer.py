"""The site footer: superusers edit it in the console, everyone reads it."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import make_tenant, make_user
from platform_settings.models import PlatformSetting

URL = "/api/platform/footer/"

FOOTER = {
    "receipt": {
        "title": {"fa": "سامون", "en": "Samoon", "ar": "سامون"},
        "sections": [{
            "id": "order", "title": {"fa": "سفارش", "en": "Order", "ar": "طلب"},
            "lines": [
                {"id": "menu", "label": {"fa": "سفارش آنلاین", "en": "Order online", "ar": "اطلب"}, "href": "/menu",
                 "note": {"fa": "۱ عدد", "en": "x1", "ar": "١"}},
                {"label": "Terms", "href": "/terms", "enabled": False},
            ],
        }],
        "totalLabel": {"fa": "جمع کل", "en": "Total", "ar": "المجموع"},
        "barcodeHref": "/discover",
    },
    "timeOfDay": {"timeZone": "Asia/Tehran", "slots": [
        {"id": "morning", "from": "06:00", "to": "11:00", "icon": "sunrise", "title": {"fa": "صبحانه کجا بریم؟", "en": "Breakfast?", "ar": "فطور؟"},
         "ctaLabel": {"fa": "کافه‌ها", "en": "Cafés", "ar": "مقاهي"}, "ctaHref": "/discover?category=cafe"},
    ]},
    "occasions": {"items": [
        {"id": "yalda", "theme": "yalda", "from": "2026-12-19", "to": "2026-12-22", "name": {"fa": "یلدا", "en": "Yalda", "ar": "يلدا"},
         "message": {"fa": "شب یلدا مبارک", "en": "Happy Yalda", "ar": "يلدا مبارك"}, "emoji": "🍉", "accent": "#b91c1c"},
    ]},
    "details": {"steamingCup": True, "trayBackToTop": False, "liveStats": True, "liveStatsMinimum": 5,
                "signature": {"fa": "ساخته‌شده با ☕ در تهران", "en": "Made with ☕ in Tehran", "ar": "صُنع بـ ☕ في طهران"}},
    "contact": {"email": "support@example.com", "phone": "021 1234 5678"},
    "socials": [{"network": "instagram", "url": "https://instagram.com/samoon"}, {"network": "telegram", "url": ""}],
    "trust": [{"id": "enamad", "name": "Enamad", "image": "https://trustseal.enamad.ir/logo.png", "href": "https://trustseal.enamad.ir/?id=1"}],
}


class SiteFooterTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.root = make_user(is_superuser=True, is_staff=True)

    def put(self, body, user=None):
        self.client.force_authenticate(user or self.root)
        return self.client.put(URL, body, format="json")

    def test_built_in_until_saved_then_everyone_reads_it(self):
        self.client.force_authenticate(None)
        body = self.client.get(URL).json()
        self.assertIsNone(body["footer"])
        self.assertEqual(set(body["stats"]), {"ordersToday", "activeBusinesses"})

        res = self.put(FOOTER)
        self.assertEqual(res.status_code, 200, res.content)
        self.client.force_authenticate(None)
        saved = self.client.get(URL, HTTP_AUTHORIZATION="Bearer expired-token").json()["footer"]
        line = saved["receipt"]["sections"][0]["lines"][0]
        self.assertEqual((line["label"]["fa"], line["href"], line["note"]["en"]), ("سفارش آنلاین", "/menu", "x1"))
        # A plain string fills every language; a line can be switched off.
        off = saved["receipt"]["sections"][0]["lines"][1]
        self.assertEqual((off["label"]["ar"], off["enabled"]), ("Terms", False))
        self.assertEqual(saved["timeOfDay"]["slots"][0]["icon"], "sunrise")
        self.assertEqual(saved["occasions"]["items"][0]["accent"], "#b91c1c")
        self.assertEqual(saved["details"]["liveStatsMinimum"], 5)
        self.assertFalse(saved["details"]["trayBackToTop"])
        # A social with no link is dropped.
        self.assertEqual(saved["socials"], [{"network": "instagram", "url": "https://instagram.com/samoon"}])
        self.assertEqual(saved["trust"][0]["id"], "enamad")

    def test_only_superusers_change_it(self):
        _, tenant = make_tenant()
        owner = tenant.owner.user
        self.assertEqual(self.put(FOOTER, owner).status_code, 403)
        self.assertEqual(self.put(FOOTER, make_user()).status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.put(URL, FOOTER, format="json").status_code, 401)
        self.assertFalse(PlatformSetting.objects.filter(key="site.footer").exists())

    def test_reset_goes_back_to_built_in(self):
        self.put(FOOTER)
        self.client.force_authenticate(self.root)
        self.assertIsNone(self.client.delete(URL).json()["footer"])
        self.assertFalse(PlatformSetting.objects.filter(key="site.footer").exists())

    def test_bad_input_is_refused(self):
        def with_line(href):
            return {"receipt": {"sections": [{"lines": [{"label": "x", "href": href}]}]}}

        for href in ("javascript:alert(1)", "//evil.example", "ftp://x", ""):
            self.assertEqual(self.put(with_line(href)).status_code, 400, href)
        self.assertEqual(self.put(with_line("mailto:hi@example.com")).status_code, 200)
        bad = [
            {"timeOfDay": {"slots": [{"from": "25:00", "to": "11:00"}]}},
            {"timeOfDay": {"timeZone": "Mars/Base"}},
            {"occasions": {"items": [{"from": "2026-12-22", "to": "2026-12-19"}]}},
            {"socials": [{"network": "myspace", "url": "https://x.example"}]},
            {"socials": [{"network": "instagram", "url": "http://insecure.example"}]},
            {"contact": {"email": "not-an-email"}},
            {"receipt": {"title": {"fa": "x" * 41}}},
            {"receipt": {"sections": [{"lines": []}] * 5}},
        ]
        for body in bad:
            self.assertEqual(self.put(body).status_code, 400, body)

    def test_display_per_page_defaults_and_choices(self):
        saved = self.put(FOOTER).json()["footer"]
        self.assertEqual(saved["display"], {"home": "open", "otherPages": "compact"})
        saved = self.put({**FOOTER, "display": {"home": "compact", "otherPages": "collapsed"}}).json()["footer"]
        self.assertEqual(saved["display"], {"home": "compact", "otherPages": "collapsed"})
        for body in ({"display": {"otherPages": "tiny"}}, {"display": {"home": None}}):
            self.assertEqual(self.put(body).status_code, 400, body)

    def test_live_stats_count_today_and_active_businesses(self):
        import uuid

        from access.tests.helpers import make_branch
        from orders.models import Order, OrderStatus

        _, tenant = make_tenant()
        branch = make_branch(tenant)
        for status in (OrderStatus.COMPLETED, OrderStatus.PENDING, OrderStatus.CANCELLED):
            Order.objects.create(order_number=f"ORD-{uuid.uuid4().hex[:8]}", branch=branch, order_type="pickup", status=status)
        cache.clear()
        stats = self.client.get(URL).json()["stats"]
        self.assertEqual(stats["ordersToday"], 2)
        self.assertGreaterEqual(stats["activeBusinesses"], 1)
