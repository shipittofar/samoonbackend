from datetime import timedelta
from unittest import skipUnless
from unittest.mock import patch

from django.core.cache import cache
from django.db import connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.tests.helpers import make_tenant, make_user
from bizcore.models import ApprovalPolicy, BusinessAudit, BusinessModule, DomainEvent, EventDelivery, LegalEntity
from bizcore.services import events, modules
from inventory.models import StockDocument, StockMove
from inventory.tests.helpers import World


class ApiCase(TestCase):
    def setUp(self):
        cache.clear()

    def call(self, method, user, url, body=None):
        client = APIClient()
        client.force_authenticate(user)
        return getattr(client, method)(url, body, format="json")


class ModuleTests(ApiCase):
    def setUp(self):
        super().setUp()
        self.owner, self.tenant = make_tenant()
        self.root = make_user(is_superuser=True)
        self.url = f"/api/modules/tenants/{self.tenant.pk}/"
        self.n = 0

    def go(self, status, user=None, version=0, reason="because", key=None):
        self.n += 1
        return self.call("post", user or self.owner, f"{self.url}inventory/",
                         {"status": status, "version": version, "reason": reason, "idempotency_key": key or f"k{self.n}"})

    def code(self, res):
        return res.status_code, res.json()["error"]["code"]

    def test_off_until_samoon_opens_it(self):
        self.assertEqual(self.call("get", self.owner, self.url).json()["results"],
                         [{"module": "inventory", "status": "off", "version": 0}])
        self.assertEqual(self.go("setup").status_code, 403)
        self.assertFalse(BusinessAudit.objects.exists())
        self.assertEqual(self.go("setup", self.root).json(), {"module": "inventory", "status": "setup", "version": 1})

    def test_the_owners_limits_come_first(self):
        self.go("setup", self.root)
        res = self.go("active", version=1)
        self.assertEqual(self.code(res), (409, "module_not_ready"))
        for action in res.json()["error"]["diagnostics"]["missing"]:
            res = self.call("put", self.owner, f"/api/approvals/tenants/{self.tenant.pk}/policies/", {
                "action": action, "rows": [{"min_value": "0", "mode": "review"},
                                           {"min_value": "500000", "mode": "before"}]})
            self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.go("active", version=1).status_code, 200)
        self.assertEqual(self.code(self.go("off", version=2)), (409, "module_transition"))
        self.assertEqual(self.go("paused", version=2).status_code, 200)
        history = self.call("get", self.owner, f"{self.url}history/").json()["results"]
        self.assertEqual(history[0]["before"], {"status": "active"})
        self.assertEqual((history[0]["reason"], history[0]["actor_id"]), ("because", str(self.owner.pk)))

    def test_repeats_and_conflicts(self):
        self.assertEqual(self.go("setup", self.root, key="a").json(), self.go("setup", self.root, key="a").json())
        self.assertEqual(BusinessAudit.objects.count(), 1)
        self.assertEqual(self.code(self.go("off", self.root, key="a")), (409, "idempotency_key_reused"))
        self.assertEqual(self.code(self.go("off", version=0)), (409, "version_conflict"))
        self.assertEqual(self.go("off", version=1, reason=" ").status_code, 400)

    def test_only_the_owner(self):
        w = World()
        admin, _ = w.staff("admin", all_locations=True)
        stranger, _ = make_tenant()
        for user in (admin, stranger):
            res = self.call("post", user, f"/api/modules/tenants/{w.tenant.pk}/inventory/",
                            {"status": "paused", "version": 0, "reason": "x", "idempotency_key": "k"})
            self.assertEqual(res.status_code, 403)
            for url in (f"/api/modules/tenants/{w.tenant.pk}/history/", f"/api/approvals/tenants/{w.tenant.pk}/policies/"):
                self.assertEqual(self.call("get", user, url).status_code, 403)
        self.assertEqual(modules.status_of(w.tenant.pk, "inventory"), "active")

    def test_bad_limits(self):
        url = f"/api/approvals/tenants/{self.tenant.pk}/policies/"
        for rows in ([], [{"min_value": "5", "mode": "none"}], [{"min_value": "0", "mode": "x"}],
                     [{"min_value": "-1", "mode": "none"}], [{"min_value": "0", "mode": "none"}] * 2):
            res = self.call("put", self.owner, url, {"action": "inventory.waste", "rows": rows})
            self.assertEqual(res.status_code, 400, rows)
        self.assertFalse(ApprovalPolicy.objects.exists())

    def test_a_business_without_the_module_can_still_be_deleted(self):
        LegalEntity.objects.create(tenant=self.tenant, name="Company")
        self.tenant.delete()


class ApprovalApiTests(ApiCase):
    def test_queue_and_decision(self):
        from inventory.services import ledger

        w, other = World(), World()
        w.receive(10, 100)
        keeper, _ = w.staff("storekeeper")
        manager, _ = w.staff("manager")
        cashier, _ = w.staff("cashier")
        request = ledger.ask_approval(user=keeper, draft=w.draft("waste", w.line(-1, -10), reason="spoiled"))
        url = f"/api/approvals/tenants/{w.tenant.pk}/requests/"
        self.assertEqual(self.call("get", manager, url).json()["results"][0]["value"], "10.0000")
        mine = self.call("get", keeper, url).json()["results"]
        self.assertEqual(len(mine), 1)
        self.assertNotIn("value", mine[0])
        self.assertEqual(self.call("get", cashier, url).json()["results"], [])
        self.assertEqual(self.call("get", other.owner, url).status_code, 403)
        for user in (keeper, cashier, other.owner):
            self.assertEqual(self.call("post", user, f"{url}{request.pk}/decide/", {"approve": True}).status_code, 403)
        foreign = f"/api/approvals/tenants/{other.tenant.pk}/requests/{request.pk}/decide/"
        self.assertEqual(self.call("post", other.owner, foreign, {"approve": True}).status_code, 404)
        res = self.call("post", manager, f"{url}{request.pk}/decide/", {"approve": True})
        self.assertEqual((res.status_code, res.json()["status"]), (200, "approved"))


class EventTests(TestCase):
    def setUp(self):
        _, self.tenant = make_tenant()
        patcher = patch.dict(events._consumers, {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def emit(self, key="1"):
        return events.emit(tenant_id=self.tenant.pk, type="sale", key=key, payload={"n": 1})

    def test_a_failure_undoes_its_work_and_is_tried_again(self):
        fail = [True]

        def handler(event):
            LegalEntity.objects.create(tenant=self.tenant, name=f"made by {event.pk}")
            if fail[0]:
                raise RuntimeError("the server stopped")

        events.consumer("sale", "stock", handler)
        self.emit()
        self.assertEqual(events.deliver(), {"done": 0, "failed": 1})
        self.assertFalse(LegalEntity.objects.exists())
        self.assertEqual(events.deliver(), {"done": 0, "failed": 0})  # waits before the next try
        fail[0] = False
        EventDelivery.objects.update(next_try_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(events.deliver(), {"done": 1, "failed": 0})
        self.assertEqual(events.deliver(), {"done": 0, "failed": 0})
        self.assertEqual(LegalEntity.objects.count(), 1)

    def test_never_dropped(self):
        events.consumer("sale", "stock", lambda e: 1 / 0)
        self.emit()
        for _ in range(events.MAX_ATTEMPTS + 2):
            EventDelivery.objects.update(next_try_at=timezone.now() - timedelta(seconds=1))
            events.deliver()
        row = EventDelivery.objects.get()
        self.assertEqual((row.status, row.attempts), ("failed", events.MAX_ATTEMPTS))
        self.assertIn("ZeroDivisionError", row.last_error)
        events.retry(row.pk)
        self.assertEqual(EventDelivery.objects.get().status, "pending")

    @skipUnless(connection.vendor == "postgresql", "checked by PostgreSQL at commit")
    def test_one_bad_event_does_not_stop_the_others(self):
        w = World()
        site, at = w.site, timezone.now()

        def handler(event):
            if event.key.endswith("bad"):  # a move of a document that is never posted
                doc = StockDocument.objects.create(tenant=w.tenant, site=site, type="receipt", occurred_at=at, created_by=w.owner)
                StockMove.objects.create(document=doc, line=1, kind="receipt", site=site, pool=w.pool, item=w.flour,
                                         location=w.store, qty=1, value=1, occurred_at=at, posted_at=at)

        events.consumer("sale", "stock", handler)
        self.emit("bad")
        self.emit("good")
        self.assertEqual(events.deliver(), {"done": 1, "failed": 1})
        self.assertFalse(StockMove.objects.exists())

    def test_stored_once_and_only_with_its_change(self):
        from django.db import IntegrityError

        self.emit()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.emit()
        with self.assertRaises(RuntimeError), transaction.atomic():
            self.emit("2")
            raise RuntimeError
        self.assertEqual(DomainEvent.objects.count(), 1)
