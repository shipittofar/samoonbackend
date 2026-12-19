"""Promotions API in the frontend's shape: who may read and change, which run
now on the business's clock, and schedule/type validation."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from menu.models import MenuCategory, MenuItem
from orders.tests.test_console_websocket import make_branch, make_tenant_with_owner, make_user
from promotions import services
from promotions.models import Promotion

URL = "/api/promotions/"
TEHRAN = ZoneInfo("Asia/Tehran")


def api(user=None):
    c = APIClient()
    if user is not None:
        c.force_authenticate(user)
    return c


def payload(**over):
    body = {
        "name": "Happy hour",
        "description": "20% off drinks",
        "type": "happy_hour",
        "discountPercent": 20,
        "applicableItemIds": [],
        "active": True,
        "schedule": {"startAt": (timezone.now() - timedelta(days=1)).isoformat(),
                     "weekdays": [1, 2, 3, 4, 5], "timeWindowStart": "16:00", "timeWindowEnd": "19:00"},
    }
    body.update(over)
    return body


class Base(TestCase):
    def setUp(self):
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, time_zone="Asia/Tehran")
        self.q = f"?tenantId={self.tenant.id}"

    def make(self, **kw):
        defaults = {"tenant": self.tenant, "name": "Promo", "type": "percentage_discount",
                    "discount_percent": Decimal("10"), "start_at": timezone.now() - timedelta(days=1)}
        defaults.update(kw)
        return Promotion.objects.create(**defaults)


class ReadTests(Base):
    def test_active_route_exists_and_is_public(self):
        self.make(name="On")
        r = api().get(f"{URL}active/{self.q}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([p["name"] for p in r.json()], ["On"])

    def test_shape_matches_frontend(self):
        p = self.make(type="happy_hour", discount_percent=Decimal("20"), weekdays=[1, 2],
                      time_window_start=time(16), time_window_end=time(19))
        body = api().get(f"{URL}{p.id}/{self.q}").json()
        self.assertEqual(body["discountPercent"], 20)
        self.assertNotIn("discountAmount", body)
        self.assertEqual(body["schedule"]["weekdays"], [1, 2])
        self.assertEqual(body["schedule"]["timeWindowStart"], "16:00")
        self.assertNotIn("endAt", body["schedule"])
        for key in ("id", "applicableItemIds", "active", "created_at", "updated_at"):
            self.assertIn(key, body)

    def test_missing_or_bad_tenant(self):
        self.assertEqual(api().get(f"{URL}active/").status_code, 400)
        self.assertEqual(api().get(f"{URL}active/?tenantId=nope").status_code, 400)
        self.assertEqual(api().get(f"{URL}active/?tenantId=6f0c1b7e-0000-4000-8000-000000000000").status_code, 404)

    def test_guests_see_only_switched_on(self):
        self.make(name="On")
        off = self.make(name="Off", active=False)
        self.assertEqual([p["name"] for p in api().get(f"{URL}{self.q}").json()], ["On"])
        self.assertEqual(api().get(f"{URL}{off.id}/{self.q}").status_code, 404)
        self.assertEqual(len(api(self.owner).get(f"{URL}{self.q}").json()), 2)

    def test_other_business_promotions_stay_apart(self):
        _, other = make_tenant_with_owner()
        p = self.make(tenant=other)
        self.assertEqual(api().get(f"{URL}active/{self.q}").json(), [])
        self.assertEqual(api().get(f"{URL}{p.id}/{self.q}").status_code, 404)


class RunningTests(Base):
    def at(self, y, m, d, hh, mm):
        return datetime(y, m, d, hh, mm, tzinfo=TEHRAN)

    def test_dates(self):
        now = timezone.now()
        self.make(name="Future", start_at=now + timedelta(hours=1))
        self.make(name="Ended", end_at=now - timedelta(minutes=1))
        self.make(name="Off", active=False)
        self.make(name="Open-ended")
        self.assertEqual([p.name for p in services.running(self.tenant, now)], ["Open-ended"])

    def test_weekday_and_window_on_business_clock(self):
        p = self.make(start_at=self.at(2026, 1, 1, 0, 0), weekdays=[1],  # Monday
                      time_window_start=time(16), time_window_end=time(19))
        monday = (2026, 12, 21)
        self.assertTrue(services.is_running(p, self.at(*monday, 16, 0)))
        self.assertFalse(services.is_running(p, self.at(*monday, 19, 0)))  # end is exclusive
        self.assertFalse(services.is_running(p, self.at(*monday, 15, 59)))
        self.assertFalse(services.is_running(p, self.at(2026, 12, 22, 17, 0)))  # Tuesday
        # 13:00 UTC is 16:30 in Tehran: inside the window, whatever the server zone.
        self.assertTrue(services.is_running(p, datetime(2026, 12, 21, 13, 0, tzinfo=ZoneInfo("UTC"))))

    def test_zone_comes_from_branch(self):
        self.assertEqual(services.tenant_zone(self.tenant).key, "Asia/Tehran")
        _, other = make_tenant_with_owner()
        make_branch(other, time_zone="Europe/Berlin")
        self.assertEqual(services.tenant_zone(other).key, "Europe/Berlin")


class WriteTests(Base):
    def test_owner_creates_updates_and_activates(self):
        c = api(self.owner)
        r = c.post(f"{URL}{self.q}", payload(), format="json")
        self.assertEqual(r.status_code, 201, r.content)
        pid = r.json()["id"]
        r = c.patch(f"{URL}{pid}/{self.q}", {"active": False}, format="json")
        self.assertFalse(r.json()["active"])
        self.assertEqual(r.json()["schedule"]["timeWindowStart"], "16:00")  # untouched
        r = c.post(f"{URL}{pid}/activate/{self.q}")
        self.assertTrue(r.json()["active"])

    def test_schedule_is_replaced_whole(self):
        c = api(self.owner)
        pid = c.post(f"{URL}{self.q}", payload(), format="json").json()["id"]
        start = timezone.now().isoformat()
        body = c.patch(f"{URL}{pid}/{self.q}", {"schedule": {"startAt": start}}, format="json").json()
        self.assertEqual(set(body["schedule"]), {"startAt"})

    def test_changing_type_drops_the_other_discount(self):
        c = api(self.owner)
        pid = c.post(f"{URL}{self.q}", payload(), format="json").json()["id"]
        body = c.patch(f"{URL}{pid}/{self.q}", {"type": "fixed_discount", "discountAmount": 50000},
                       format="json").json()
        self.assertEqual(body["discountAmount"], 50000)
        self.assertNotIn("discountPercent", body)
        body = c.patch(f"{URL}{pid}/{self.q}", {"type": "buy_one_get_one"}, format="json").json()
        self.assertNotIn("discountAmount", body)

    def test_validation(self):
        c = api(self.owner)
        now = timezone.now()
        bad = [
            payload(discountPercent=None),
            payload(discountPercent=120),
            payload(type="fixed_discount", discountPercent=None),
            payload(schedule={"startAt": now.isoformat(), "endAt": (now - timedelta(hours=1)).isoformat()}),
            payload(schedule={"startAt": now.isoformat(), "timeWindowStart": "19:00", "timeWindowEnd": "16:00"}),
            payload(schedule={"startAt": now.isoformat(), "weekdays": [0, 8]}),
            payload(applicableItemIds=["item-latte"]),
        ]
        for body in bad:
            self.assertEqual(c.post(f"{URL}{self.q}", body, format="json").status_code, 400, body)

    def test_item_ids_must_be_this_business(self):
        branch = self.branch
        cat = MenuCategory.objects.create(branch=branch, name="Coffee")
        mine = MenuItem.objects.create(branch=branch, category=cat, name="Latte", price=Decimal("1"))
        _, other = make_tenant_with_owner()
        ob = make_branch(other)
        theirs = MenuItem.objects.create(branch=ob, category=MenuCategory.objects.create(branch=ob, name="X"),
                                         name="Tea", price=Decimal("1"))
        c = api(self.owner)
        r = c.post(f"{URL}{self.q}", payload(applicableItemIds=[str(mine.id)]), format="json")
        self.assertEqual(r.json()["applicableItemIds"], [str(mine.id)])
        r = c.post(f"{URL}{self.q}", payload(applicableItemIds=[str(theirs.id)]), format="json")
        self.assertEqual(r.status_code, 400)

    def test_guests_and_strangers_cannot_change(self):
        p = self.make()
        for client in (api(), api(make_user())):
            self.assertIn(client.post(f"{URL}{self.q}", payload(), format="json").status_code, (401, 403))
            self.assertIn(client.patch(f"{URL}{p.id}/{self.q}", {"active": False}, format="json").status_code,
                          (401, 403))
            self.assertIn(client.post(f"{URL}{p.id}/activate/{self.q}").status_code, (401, 403))

    def test_staff_with_manage_permission(self):
        staff = make_user()
        with mock.patch("access.selectors.permission_dal.permission_selector.user_has_permissions",
                        return_value=True):
            r = api(staff).post(f"{URL}{self.q}", payload(), format="json")
        self.assertEqual(r.status_code, 201)
