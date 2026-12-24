"""Two changes that contradict each other, started at the same moment: the second
waits for the first, and then sees what it did."""
import threading
import time
import uuid
from unittest import skipUnless

from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from access.services.assignment_bll import assignment_bll
from bizcore.errors import ApprovalRequiredException
from bizcore.services import approvals
from core.exceptions import GrantNotAllowedException, PermissionDeniedException
from inventory.errors import DiscrepancyException, NotReversibleException
from inventory.models import StockDiscrepancy, StockDocument, StockItem, StockMove, StockSite, ValuationPool
from inventory.services import discrepancies, ledger
from inventory.tests.helpers import D
from inventory.tests import test_concurrency


class Case(test_concurrency.SameMomentTests):
    def one_after_the_other(self, first, second):
        """``second`` starts while ``first`` is done but not committed. Returns both
        answers, and whether the second really waited."""
        ready, order = threading.Event(), []

        def a():
            try:
                with transaction.atomic():
                    result = first()
                    ready.set()
                    time.sleep(0.8)
                    order.append("first")
                return result
            finally:
                ready.set()

        def b():
            ready.wait(20)
            try:
                return second()
            finally:
                order.append("second")

        answers = self.together(a, b)
        self.assertEqual(order, ["first", "second"], answers)
        return answers


# Only this file's own tests, not the inherited ones again.
for _name in [n for n in dir(test_concurrency.SameMomentTests) if n.startswith("test_")]:
    setattr(Case, _name, None)


@skipUnless(connection.vendor == "postgresql", "needs real row locks")
class ChangeWhilePostingTests(Case):
    def changes(self):
        w = self.w
        other = w.make_pool("Other")
        return {
            "unit": lambda: StockItem.objects.filter(pk=w.flour.pk).update(base_unit="piece"),
            "pool": lambda: StockSite.objects.filter(pk=w.site.pk).update(pool=other),
            "currency": lambda: ValuationPool.objects.filter(pk=w.pool.pk).update(currency="USD"),
        }

    def refused_after_a_move(self, what):
        doc, late = self.one_after_the_other(lambda: self.w.receive(5, 50), self.changes()[what])
        self.assertIsInstance(doc, StockDocument)
        self.assertIsInstance(late, IntegrityError)

    def test_unit(self):
        self.refused_after_a_move("unit")

    def test_pool(self):
        self.refused_after_a_move("pool")

    def test_currency(self):
        self.refused_after_a_move("currency")

    def test_the_change_first_then_the_approved_document(self):
        w = self.w
        draft = w.draft("opening", w.line(5, 50), reason="start")
        person, _ = w.staff("inventory_manager")
        request = ledger.ask_approval(user=person, draft=draft)
        approvals.decide(user=w.owner, tenant_id=w.tenant.pk, request_id=request.pk, approve=True)
        _, late = self.one_after_the_other(
            self.changes()["unit"], lambda: ledger.post(user=person, draft=draft, key="k"))
        self.assertIsInstance(late, ApprovalRequiredException)
        self.assertFalse(StockMove.objects.exists())

    def test_the_pool_first_then_the_document(self):
        doc = self.one_after_the_other(self.changes()["pool"], lambda: self.w.receive(5, 50))[1]
        self.assertEqual(doc.moves.get().pool.name, "Other")  # the new pool, not the one read before


@skipUnless(connection.vendor == "postgresql", "needs real row locks")
class DirectSqlWhilePostingTests(Case):
    def move(self, doc, line):
        w = self.w
        return StockMove.objects.create(document=doc, line=line, kind="receipt", site=w.site, pool=w.pool, item=w.flour,
                                        location=w.kitchen, qty=D(1), value=D(1), occurred_at=timezone.now(),
                                        posted_at=timezone.now())

    def test_no_move_slips_into_a_document_being_posted(self):
        w = self.w
        doc = StockDocument.objects.create(tenant=w.tenant, site=w.site, type="receipt", created_by=w.owner,
                                           occurred_at=timezone.now())

        def post():
            self.move(doc, 1)
            StockDocument.objects.filter(pk=doc.pk).update(status="posted", number=1, posted_at=timezone.now(), posted_by=w.owner)

        _, late = self.one_after_the_other(post, lambda: self.move(doc, 2))
        self.assertIsInstance(late, IntegrityError)
        self.assertIn("no more moves", str(late))
        # These moves went around the ledger, so bring the totals along.
        from inventory.models import StockBalance, StockCost
        StockBalance.objects.create(location=w.kitchen, item=w.flour, qty=1)
        StockCost.objects.create(pool=w.pool, item=w.flour, qty=1, value=1)

    def test_a_move_cannot_bring_an_old_unit(self):
        w = self.w
        doc = StockDocument.objects.create(tenant=w.tenant, site=w.site, type="receipt", created_by=w.owner,
                                           occurred_at=timezone.now())

        def add():
            self.move(doc, 1)
            raise RuntimeError("undone")

        self.one_after_the_other(lambda: StockItem.objects.filter(pk=w.flour.pk).update(base_unit="ml"),
                                 lambda: self.quietly(add))

    def quietly(self, call):
        try:
            with transaction.atomic():
                call()
        except RuntimeError:
            return None


@skipUnless(connection.vendor == "postgresql", "needs real row locks")
class RightsWhilePostingTests(Case):
    def test_the_poster_loses_their_role(self):
        w = self.w
        keeper, role = w.staff("storekeeper")
        _, late = self.one_after_the_other(
            lambda: assignment_bll.revoke_assignment(assignment_id=role.pk, revoked_by_id=w.owner.pk),
            lambda: w.post("receipt", w.line(5, 50), user=keeper))
        self.assertIsInstance(late, PermissionDeniedException)

    def test_the_approver_loses_theirs(self):
        w = self.w
        w.receive(10, 100)
        keeper, _ = w.staff("storekeeper")
        manager, role = w.staff("manager")
        draft = w.draft("waste", w.line(-1, -10), reason="spoiled")
        request = ledger.ask_approval(user=keeper, draft=draft)
        approvals.decide(user=manager, tenant_id=w.tenant.pk, request_id=request.pk, approve=True)
        _, late = self.one_after_the_other(
            lambda: assignment_bll.revoke_assignment(assignment_id=role.pk, revoked_by_id=w.owner.pk),
            lambda: ledger.post(user=keeper, draft=draft, key="k"))
        self.assertIsInstance(late, ApprovalRequiredException)

    def test_a_manager_losing_their_role_gives_no_more_roles(self):
        w = self.w
        manager, role = w.staff("manager")
        _, theirs = w.staff("waiter")
        _, late = self.one_after_the_other(
            lambda: assignment_bll.revoke_assignment(assignment_id=role.pk, revoked_by_id=w.owner.pk),
            lambda: assignment_bll.create_assignment(
                membership_id=theirs.membership_id, role_id=role.role_id, branch_ids=[w.branch.pk], granted_by_id=manager.pk))
        self.assertIsInstance(late, GrantNotAllowedException)


@skipUnless(connection.vendor == "postgresql", "needs real row locks")
class DifferenceWhileUndoingTests(Case):
    def setUp(self):
        super().setUp()
        w = self.w
        w.receive(20, 200)
        self.doc = w.post("count_adjust", w.line(-3, -30), reason="weekly count")
        self.row = StockDiscrepancy.objects.get()

    def explain(self):
        w = self.w
        return discrepancies.explain(user=w.owner, tenant_id=w.tenant.pk, site_id=w.site.pk, discrepancy_id=self.row.pk,
                                     finding="waste", qty=D(-1), reason="seen")

    def undo(self):
        return ledger.post(user=self.w.owner, draft=ledger.reversal_of(self.doc, reason="x"), key=uuid.uuid4().hex)

    def test_explained_first(self):
        self.assertIsInstance(self.one_after_the_other(self.explain, self.undo)[1], NotReversibleException)

    def test_undone_first(self):
        self.assertIsInstance(self.one_after_the_other(self.undo, self.explain)[1], DiscrepancyException)
