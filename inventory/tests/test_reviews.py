from unittest import skipUnless

from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from bizcore.errors import AlreadyReviewedException, ModuleOffException, ReasonRequiredException, SelfApprovalException
from bizcore.models import BusinessAudit, BusinessModule
from core.exceptions import PermissionDeniedException
from inventory.errors import DocumentNotFoundException
from inventory.models import StockReview
from inventory.services import reviews
from inventory.tests.helpers import World


class ReviewTests(TestCase):
    def setUp(self):
        self.w = w = World()
        w.receive(100, 1000)
        w.limit("inventory.waste", "review")
        self.keeper, _ = w.staff("storekeeper")
        self.manager, _ = w.staff("manager")
        self.doc = w.post("waste", w.line(-1, -10), reason="spoiled", user=self.keeper)

    def review(self, user, outcome="fine", note="", doc=None, tenant=None):
        return reviews.review(user=user, tenant_id=(tenant or self.w.tenant).pk, document_id=(doc or self.doc).pk,
                              outcome=outcome, note=note)

    def waiting(self, user):
        return list(reviews.waiting(user=user, tenant_id=self.w.tenant.pk, site_id=self.w.site.pk))

    def test_waits_until_someone_looks(self):
        self.assertEqual(self.waiting(self.manager), [self.doc])
        made = self.review(self.manager)
        self.assertEqual(self.waiting(self.manager), [])
        self.assertEqual(self.review(self.manager), made)  # sent twice
        with self.assertRaises(AlreadyReviewedException):
            self.review(self.w.owner)
        self.doc.refresh_from_db()
        self.assertTrue(self.doc.needs_review)  # the document itself is as it was
        self.assertEqual(BusinessAudit.objects.filter(action="inventory.review").count(), 1)

    def test_who_may(self):
        other = World()
        far, _ = self.w.staff("cashier")
        for user in (self.keeper, far, other.owner):
            with self.assertRaises(PermissionDeniedException):
                self.review(user)
            with self.assertRaises(PermissionDeniedException):
                self.waiting(user)
        with self.assertRaises(DocumentNotFoundException):
            self.review(other.owner, tenant=other.tenant)

    def test_not_ones_own_except_the_owner(self):
        w = self.w
        own = w.post("waste", w.line(-1, -10), reason="spoiled", user=self.manager)
        with self.assertRaises(SelfApprovalException):
            self.review(self.manager, doc=own)
        owners = w.post("waste", w.line(-1, -10), reason="spoiled")
        self.assertTrue(self.review(w.owner, doc=owners).own_document)

    def test_a_problem_needs_words_and_the_module(self):
        with self.assertRaises(ReasonRequiredException):
            self.review(self.manager, "problem", " ")
        BusinessModule.objects.update(status="paused")
        with self.assertRaises(ModuleOffException):
            self.review(self.manager)
        BusinessModule.objects.update(status="active")
        self.assertEqual(self.review(self.manager, "problem", "wrong item").outcome, "problem")

    def test_only_what_waits(self):
        with self.assertRaises(AlreadyReviewedException):
            self.review(self.manager, doc=self.w.receive(1, 10))

    @skipUnless(connection.vendor == "postgresql", "rules kept by PostgreSQL")
    def test_direct_sql(self):
        def refused(sql, *args, why):
            with self.assertRaisesRegex(IntegrityError, why), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql, args)

        add = ("insert into stock_review (document_id, outcome, note, reviewed_by_id, own_document, created_at)"
               " values (%s, 'fine', '', %s, %s, now())")
        refused(add, self.w.receive(1, 10).pk, self.manager.pk, False, why="waits for no review")
        refused(add, self.doc.pk, self.keeper.pk, False, why="own document says so")
        self.review(self.manager)
        refused(add, self.doc.pk, self.w.owner.pk, False, why="unique")
        refused("update stock_review set note = 'x'", why="never changed")
        refused("delete from stock_review", why="never changed")
        self.assertEqual(StockReview.objects.count(), 1)
