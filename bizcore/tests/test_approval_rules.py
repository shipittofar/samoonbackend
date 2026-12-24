"""Approvals: what the code allows, and what PostgreSQL refuses without it."""
import uuid
from datetime import timedelta
from unittest import skipUnless

from django.core.cache import cache
from django.db import IntegrityError, connection, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.models import Permission, PermissionOverride
from access.services.assignment_bll import assignment_bll
from access.services.membership_bll import membership_service
from access.tests.helpers import make_user
from bizcore.errors import ApprovalClosedException, ApprovalRequiredException, ModuleOffException
from bizcore.models import ApprovalDecision, ApprovalRequest, BusinessModule, RequestKey
from bizcore.services import approvals
from core.exceptions import PermissionDeniedException
from inventory.errors import InvalidStockLineException
from inventory.services import ledger
from inventory.tests.helpers import World
from tenants.models import Owner

pg = skipUnless(connection.vendor == "postgresql", "rules kept by PostgreSQL")


class Case(TestCase):
    def setUp(self):
        cache.clear()
        self.w = World()
        self.w.receive(100, 1000)
        self.keeper, _ = self.w.staff("storekeeper")
        self.manager, self.managers_role = self.w.staff("manager")
        self.draft = self.waste()

    def waste(self, qty=-1, value=-10, **kw):
        return self.w.draft("waste", self.w.line(qty, value), reason="spoiled", **kw)

    def ask(self, draft=None, user=None):
        return ledger.ask_approval(user=user or self.keeper, draft=draft or self.draft)

    def decide(self, request, user=None, approve=True):
        return approvals.decide(user=user or self.manager, tenant_id=self.w.tenant.pk, request_id=request.pk,
                                approve=approve, note="n")

    def go(self, draft=None, user=None):
        return ledger.post(user=user or self.keeper, draft=draft or self.draft, key=uuid.uuid4().hex)

    def not_approved(self, **kw):
        with self.assertRaises(ApprovalRequiredException):
            self.go(**kw)


class ApproverTodayTests(Case):
    """Whoever approved must still be allowed to at the moment of posting."""

    def setUp(self):
        super().setUp()
        self.request = self.decide(self.ask())

    def test_nothing_changed(self):
        self.assertEqual(self.go().approved_by, self.manager)

    def test_role_taken_away(self):
        assignment_bll.revoke_assignment(assignment_id=self.managers_role.pk, revoked_by_id=self.w.owner.pk)
        self.not_approved()

    def test_role_ended(self):
        self.managers_role.valid_until = timezone.now() - timedelta(minutes=1)
        self.managers_role.save()
        self.not_approved()

    def test_suspended_removed_or_closed_account(self):
        m = self.managers_role.membership
        membership_service.update_membership(tenant_id=self.w.tenant.pk, membership_id=m.pk, status="suspended")
        self.not_approved()
        membership_service.update_membership(tenant_id=self.w.tenant.pk, membership_id=m.pk, status="active")
        self.manager.is_active = False
        self.manager.save()
        self.not_approved()

    def test_permission_denied(self):
        PermissionOverride.objects.create(membership=self.managers_role.membership, effect="deny", created_by=self.w.owner,
                                          permission=Permission.objects.get(slug="approvals.decide"))
        self.not_approved()

    def test_a_new_approval_can_be_asked_for(self):
        assignment_bll.revoke_assignment(assignment_id=self.managers_role.pk, revoked_by_id=self.w.owner.pk)
        again = self.ask()
        self.assertNotEqual(again.pk, self.request.pk)
        self.request.refresh_from_db()
        self.assertEqual((self.request.status, again.status), ("cancelled", "pending"))
        self.decide(again, self.w.owner)
        self.assertEqual(self.go().approved_by, self.w.owner)

    def test_one_of_two_left(self):
        self.w.limit("inventory.waste", "before", count=2)
        second, role = self.w.staff("inventory_manager")
        third, _ = self.w.staff("manager")
        draft = self.waste()
        request = self.ask(draft)
        self.decide(request)
        assignment_bll.revoke_assignment(assignment_id=self.managers_role.pk, revoked_by_id=self.w.owner.pk)
        self.assertEqual(self.decide(request, second).status, "pending")  # only one of them still counts
        self.assertEqual(self.decide(request, third).status, "approved")
        self.go(draft)

    def test_an_owner_who_sold_the_business(self):
        draft = self.waste()
        self.decide(self.ask(draft, self.w.owner), self.w.owner)
        self.w.tenant.owner = Owner.objects.create(user=make_user())
        self.w.tenant.save()
        self.not_approved(draft=draft)


class ApprovedContentTests(Case):
    """An approval fits only the same document, meaning the same thing."""

    def approved(self):
        # Goods without moves yet, so the database still lets their unit change.
        keeper, _ = self.w.staff("inventory_manager")
        self.item = self.w.item("sugar")
        draft = self.w.draft("opening", self.w.line(5, 50, item=self.item), reason="start")
        self.decide(self.ask(draft, keeper))
        return keeper, draft

    def test_nothing_changed(self):
        keeper, draft = self.approved()
        self.assertEqual(self.go(draft, keeper).approved_by, self.manager)

    def test_anything_the_numbers_depend_on(self):
        store = self.w.store
        changes = {
            "unit": lambda: type(self.item).objects.filter(pk=self.item.pk).update(base_unit="piece"),
            "name": lambda: type(self.item).objects.filter(pk=self.item.pk).update(name="saffron"),
            "tracking": lambda: type(self.item).objects.filter(pk=self.item.pk).update(tracking="expiry"),
            "place": lambda: type(store).objects.filter(pk=store.pk).update(name="Shop window"),
        }
        for what, change in changes.items():
            with self.subTest(what):
                point = transaction.savepoint()
                keeper, draft = self.approved()
                change()
                with self.assertRaises(InvalidStockLineException if what == "tracking" else ApprovalRequiredException):
                    self.go(draft, keeper)
                self.assertFalse(self.item.moves.exists())
                transaction.savepoint_rollback(point)

    def test_the_pool_and_its_currency(self):
        w = self.w
        central, main = w.central()
        person, role = w.staff("inventory_manager")
        from inventory.models import StockSiteAccess
        StockSiteAccess.objects.create(site=central, assignment=role, granted_by=w.owner)
        for change in ({"currency": "USD"}, {"legal_entity": type(w.entity).objects.create(tenant=w.tenant, name="Other")}):
            draft = w.draft("opening", w.line(5, 50, at=main), site=central, reason="start")
            self.decide(self.ask(draft, person), w.owner)
            type(w.pool).objects.filter(pk=central.pool_id).update(**change)
            self.not_approved(draft=draft, user=person)


class ModuleOffTests(Case):
    def call(self, user, method, path, body=None):
        client = APIClient()
        client.force_authenticate(user)
        res = getattr(client, method)(f"/api/approvals/tenants/{self.w.tenant.pk}/{path}", body, format="json")
        return res.status_code, (res.json().get("error") or {}).get("code")

    def tries(self, request):
        rows = {"action": "inventory.waste", "rows": [{"min_value": "0", "mode": "review"}]}
        return {
            "list": self.call(self.manager, "get", "requests/"),
            "policies": self.call(self.w.owner, "get", "policies/"),
            "set policies": self.call(self.w.owner, "put", "policies/", rows),
            "decide": self.call(self.manager, "post", f"requests/{request.pk}/decide/", {"approve": True}),
            "withdraw": self.call(self.keeper, "post", f"requests/{request.pk}/withdraw/"),
        }

    def test_off_paused_and_on(self):
        request = self.ask()
        off = (403, "module_off")
        BusinessModule.objects.update(status="off")
        self.assertEqual(set(self.tries(request).values()), {off})
        BusinessModule.objects.update(status="paused")
        got = self.tries(request)
        self.assertEqual([k for k, v in got.items() if v == off], ["set policies", "decide", "withdraw"])
        for call in (lambda: self.ask(self.waste()), lambda: self.decide(request)):
            with self.assertRaises(ModuleOffException):
                call()
        request.refresh_from_db()
        self.assertEqual((request.status, request.decisions.count()), ("pending", 0))
        BusinessModule.objects.update(status="active")
        self.assertEqual({v for v in self.tries(request).values()}, {(200, None)})


class RepeatTests(Case):
    """A repeat shows the document only to someone who may still work with it."""

    def test_after_the_role_is_gone(self):
        w = self.w
        keeper, role = w.staff("storekeeper")
        draft = w.draft("receipt", w.line(5, 50))
        first = ledger.post(user=keeper, draft=draft, key="k")
        self.assertEqual(ledger.post(user=keeper, draft=draft, key="k"), first)
        BusinessModule.objects.update(status="paused")
        self.assertEqual(ledger.post(user=keeper, draft=draft, key="k"), first)  # nothing new is written
        BusinessModule.objects.update(status="off")
        with self.assertRaises(ModuleOffException):
            ledger.post(user=keeper, draft=draft, key="k")
        BusinessModule.objects.update(status="active")
        assignment_bll.revoke_assignment(assignment_id=role.pk, revoked_by_id=w.owner.pk)
        with self.assertRaises(PermissionDeniedException):
            ledger.post(user=keeper, draft=draft, key="k")

    def test_after_losing_one_of_the_two_ends(self):
        from access.tests.helpers import make_branch
        from inventory.models import StockSite, StorageLocation

        w = self.w
        branch = make_branch(w.tenant)
        far = StockSite.objects.create(tenant=w.tenant, kind="branch", branch=branch, pool=w.pool, name="Far")
        there = StorageLocation.objects.create(site=far, name="Store")
        keeper, here = w.staff("storekeeper", branch_ids=[w.branch.pk, branch.pk])
        draft = w.draft("internal_transfer", w.line(-1, -10), w.line(1, 10, at=there))
        ledger.post(user=keeper, draft=draft, key="k")
        here.locations.filter(branch=branch).delete()
        with self.assertRaises(PermissionDeniedException):
            ledger.post(user=keeper, draft=draft, key="k")


@pg
class DirectSqlTests(Case):
    def refused(self, sql, *args, why):
        with self.assertRaisesRegex(IntegrityError, why), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, args)

    def test_a_request_keeps_its_content(self):
        request = self.ask()
        for change in ("content_hash = 'x'", "value = 1", "reason = 'x'", "required_count = 2", "action = 'x'",
                       "object_id = gen_random_uuid()", "site_id = null", "expires_at = now() + interval '1 year'"):
            self.refused(f"update biz_approval_request set {change}", why="never changes")
        self.refused("update biz_approval_request set requested_by_id = %s", self.manager.pk, why="never changes")
        self.refused("update biz_approval_request set closed_at = now()", why="stays closed")
        self.refused("delete from biz_approval_request", why="never deleted")
        request.refresh_from_db()
        self.assertEqual(request.status, "pending")

    def test_a_request_moves_only_forward_and_with_reason(self):
        set_to = "update biz_approval_request set status = '%s'"
        self.ask()
        self.refused(set_to % "approved", why="enough approvals")
        self.refused(set_to % "rejected", why="needs a rejection")
        self.refused(set_to % "used", why="only moves forward")
        self.decide(ApprovalRequest.objects.get())
        for status in ("pending", "rejected"):
            self.refused(set_to % status, why="only moves forward")
        self.go()
        for status in ("pending", "approved", "cancelled"):
            self.refused(set_to % status, why="only moves forward")

    def test_a_request_starts_as_waiting(self):
        self.ask()
        self.refused(self.copy(), why="starts as waiting")

    def columns(self):
        with connection.cursor() as cursor:
            cursor.execute("select column_name from information_schema.columns where table_name = 'biz_approval_request'"
                           " and table_schema = current_schema() order by ordinal_position")
            return [r[0] for r in cursor.fetchall()]

    def copy(self):
        new = {"id": "gen_random_uuid()", "object_id": "gen_random_uuid()", "status": "'approved'"}
        names = self.columns()
        return (f"insert into biz_approval_request ({', '.join(names)}) select "
                f"{', '.join(new.get(n, n) for n in names)} from biz_approval_request")

    def test_answers(self):
        request = self.ask()
        add = ("insert into biz_approval_decision (request_id, user_id, approved, note, own_request, created_at)"
               " values (%s, %s, true, '', %s, now())")
        self.refused(add, request.pk, self.keeper.pk, False, why="own request says so")
        self.refused(add, request.pk, self.manager.pk, True, why="own request says so")
        self.decide(request)
        self.refused(add, request.pk, self.w.owner.pk, False, why="no more answers")
        self.refused("update biz_approval_decision set approved = false", why="never changed")
        self.assertEqual(ApprovalDecision.objects.count(), 1)

    def test_a_request_key_keeps_its_result(self):
        self.assertTrue(RequestKey.objects.exists())
        for change in ("result_id = 'x'", "fingerprint = 'x'", "key = 'x'"):
            self.refused(f"update biz_request_key set {change}", why="keeps its result")

    def test_withdrawn_stays_withdrawn(self):
        request = self.ask()
        approvals.withdraw(user=self.keeper, tenant_id=self.w.tenant.pk, request_id=request.pk)
        self.refused("update biz_approval_request set status = 'pending'", why="only moves forward")
        with self.assertRaises(ApprovalClosedException):
            self.decide(request)
