import random
import uuid
from unittest import skipUnless
from unittest.mock import patch

from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from bizcore.errors import (
    ApprovalRequiredException, ModuleOffException, ReasonRequiredException, RequestKeyReusedException,
)
from bizcore.models import BusinessAudit, BusinessModule, DomainEvent, LegalEntity, RequestKey
from bizcore.services import approvals
from core.exceptions import PermissionDeniedException
from core.models.append_only import AppendOnlyError
from inventory.errors import (
    AlreadyReversedException, DiscrepancyException, InvalidStockLineException, NotReversibleException,
    SiteNotFoundException, StockInsufficientException, StockValueException, TransferPolicyMissingException,
)
from inventory.models import (
    StockBalance, StockCost, StockDiscrepancy, StockDocument, StockLot, StockLotLink, StockMove, StockSite,
    StorageLocation,
)
from inventory.services import discrepancies, ledger, verify
from inventory.tests.helpers import D, World

pg = skipUnless(connection.vendor == "postgresql", "kept by PostgreSQL itself")


class Base(TestCase):
    def setUp(self):
        self.w = World()

    def tearDown(self):
        self.assertEqual(verify.problems(), [])

    def cost(self, item=None, pool=None):
        row = StockCost.objects.filter(pool=pool or self.w.pool, item=item or self.w.flour).first()
        return (row.qty, row.value) if row else (D(0), D(0))

    def at(self, location, item=None):
        return sum(StockBalance.objects.filter(location=location, item=item or self.w.flour).values_list("qty", flat=True), D(0))


class PostingTests(Base):
    def test_receive_and_consume(self):
        w = self.w
        w.receive(10, 1_000_000)
        doc = w.receive(5, 650_000)
        self.assertEqual((doc.number, doc.status), (2, "posted"))
        w.post("consumption", w.line(-4, -440_000))
        self.assertEqual(self.cost(), (D(11), D(1_210_000)))

    def test_to_the_kitchen_is_not_consumption_and_changes_no_value(self):
        w = self.w
        w.receive(15, 1_650_000)
        before = self.cost()
        doc = w.post("internal_transfer", w.line(-6, -660_000), w.line(6, 660_000, at=w.kitchen))
        self.assertEqual(self.cost(), before)
        self.assertEqual((self.at(w.store), self.at(w.kitchen)), (D(9), D(6)))
        self.assertEqual(set(doc.moves.values_list("kind", flat=True)), {"transfer"})
        self.assertFalse(StockMove.objects.filter(kind="consumption").exists())

    def test_two_sites_valued_together(self):
        w = self.w
        _, main = w.central(pool=w.pool)
        w.receive(10, 100)
        w.post("internal_transfer", w.line(-3, -30), w.line(3, 30, at=main))
        self.assertEqual(self.cost(), (D(10), D(100)))

    def test_a_transfer_must_add_up(self):
        w = self.w
        w.receive(10, 100)
        for lines in (
            [w.line(-3, -30), w.line(2, 30, at=w.kitchen)],
            [w.line(-3, -30), w.line(3, 40, at=w.kitchen)],
            [w.line(-3, -30), w.line(3, 30, item=w.item("sugar"), at=w.kitchen)],
        ):
            with self.assertRaises(InvalidStockLineException):
                w.post("internal_transfer", *lines)

    def test_separately_valued_or_owned_sites_are_closed(self):
        w = self.w
        w.receive(10, 100)
        other = LegalEntity.objects.create(tenant=w.tenant, name="Another company")
        _, main = w.central(pool=w.make_pool("Central", entity=other))
        with self.assertRaises(TransferPolicyMissingException):
            w.post("internal_transfer", w.line(-3, -30), w.line(3, 30, at=main))

    def test_never_below_zero(self):
        w = self.w
        w.receive(3, 30)
        with self.assertRaises(StockInsufficientException) as caught:
            w.post("consumption", w.line(-4, -30))
        self.assertEqual(caught.exception.diagnostics["available"], "3.000000")
        with self.assertRaises(StockInsufficientException):  # enough in the pool, not at this place
            w.post("consumption", w.line(-1, -10, at=w.kitchen))

    def test_no_value_without_goods(self):
        w = self.w
        w.receive(3, 30)
        with self.assertRaises(StockValueException):
            w.post("consumption", w.line(-3, -29))
        with self.assertRaises(StockValueException):
            w.post("consumption", w.line(-1, -31))

    def test_bad_numbers(self):
        w = self.w
        for qty, value in (("0", "0"), ("-1", "0"), ("1", "-1"), ("1.0000001", "1"), ("1", "1.00001"), ("NaN", "1"),
                           ("Infinity", "1"), ("1E+20", "1")):
            with self.assertRaises(InvalidStockLineException, msg=qty):
                w.receive(qty, value)
        with self.assertRaises(InvalidStockLineException):
            w.post("receipt", ledger.Line(w.flour.pk, w.store.pk, 1.5, D(1)))  # a float

    def test_the_same_request_again(self):
        w = self.w
        draft = w.draft("receipt", w.line(5, 50))
        first = ledger.post(user=w.owner, draft=draft, key="k")
        self.assertEqual(ledger.post(user=w.owner, draft=draft, key="k").pk, first.pk)
        self.assertEqual(self.cost(), (D(5), D(50)))
        with self.assertRaises(RequestKeyReusedException):
            w.post("receipt", w.line(6, 50), key="k")

    def test_a_crash_leaves_nothing_and_the_retry_works(self):
        w = self.w
        w.receive(5, 50)
        counts = lambda: [m.objects.count() for m in (StockDocument, StockMove, RequestKey, DomainEvent)]
        before, draft = counts(), w.draft("consumption", w.line(-2, -20))
        for target in ("inventory.services.ledger._apply", "inventory.services.ledger.events.emit"):
            with patch(target, side_effect=RuntimeError("the server stopped")), self.assertRaises(RuntimeError):
                ledger.post(user=w.owner, draft=draft, key="again")
            self.assertEqual((counts(), self.cost()), (before, (D(5), D(50))))
        doc = ledger.post(user=w.owner, draft=draft, key="again")
        self.assertEqual((doc.number, self.cost()), (1, (D(3), D(30))))
        self.assertEqual(DomainEvent.objects.filter(key=f"stock.posted:{doc.pk}").count(), 1)

    def test_module_must_be_on(self):
        for status in ("off", "paused"):
            BusinessModule.objects.update(status=status)
            with self.assertRaises(ModuleOffException):
                self.w.receive(1, 1)
        BusinessModule.objects.all().delete()
        with self.assertRaises(ModuleOffException):
            self.w.receive(1, 1)

    def test_old_dates_need_the_permission(self):
        w = self.w
        keeper, _ = w.staff("storekeeper")
        with self.assertRaises(PermissionDeniedException):
            w.post("receipt", w.line(1, 1), user=keeper, ago=5)
        w.post("receipt", w.line(1, 1), user=keeper, ago=2)
        w.post("receipt", w.line(1, 1), ago=5)
        with self.assertRaises(InvalidStockLineException):
            w.post("receipt", w.line(1, 1), ago=-1)

    def test_random_work_always_adds_up(self):
        w, rnd = self.w, random.Random(7)
        goods = [w.flour, w.item("sugar"), w.item("milk")]
        posted = []
        for _ in range(120):
            item, place = rnd.choice(goods), rnd.choice([w.store, w.kitchen])
            other = w.kitchen if place == w.store else w.store
            qty = D(rnd.randint(1, 9_000_000)) / 1_000_000
            have, worth = self.cost(item)
            value = (worth * qty / have).quantize(D("0.0001")) if have else D(0)
            if have == qty:
                value = worth
            try:
                kind = rnd.choice(["receipt", "receipt", "consumption", "waste", "internal_transfer", "reverse"])
                with transaction.atomic():
                    if kind == "receipt":
                        posted.append(w.receive(qty, D(rnd.randint(0, 10**9)) / 10_000, item=item, at=place))
                    elif kind == "internal_transfer":
                        posted.append(w.post(kind, w.line(-qty, -value, item, place), w.line(qty, value, item, other)))
                    elif kind == "reverse" and posted:
                        ledger.post(user=w.owner, key=uuid.uuid4().hex,
                                    draft=ledger.reversal_of(rnd.choice(posted), reason="wrong"))
                    elif kind in ("consumption", "waste"):
                        posted.append(w.post(kind, w.line(-qty, -value, item, place), reason="r"))
            except (StockInsufficientException, StockValueException, AlreadyReversedException):
                pass
        self.assertGreater(len(posted), 50)
        self.assertEqual(verify.problems(), [])


class ReversalTests(Base):
    def reverse(self, doc, user=None, reason="wrong"):
        return ledger.post(user=user or self.w.owner, draft=ledger.reversal_of(doc, reason=reason), key=uuid.uuid4().hex)

    def test_undoes_exactly_and_once(self):
        w = self.w
        w.receive(10, 100)
        doc = w.post("consumption", w.line(-4, -40))
        w.receive(10, 300)  # the average has changed since
        back = self.reverse(doc)
        self.assertEqual(self.cost(), (D(20), D(400)))
        self.assertEqual((back.reverses_id, back.moves.get().kind), (doc.pk, "consumption"))
        with self.assertRaises(AlreadyReversedException):
            self.reverse(doc)
        with self.assertRaises(NotReversibleException):
            self.reverse(back)
        with self.assertRaises(ReasonRequiredException):
            self.reverse(w.receive(1, 1), reason=" ")
        doc.refresh_from_db()
        self.assertEqual(doc.moves.get().qty, D(-4))

    def test_not_when_the_goods_are_gone(self):
        w = self.w
        doc = w.receive(10, 100)
        w.post("consumption", w.line(-4, -40))
        with self.assertRaises(StockInsufficientException):
            self.reverse(doc)

    def test_must_match_the_original(self):
        w = self.w
        doc = w.receive(10, 100)
        with self.assertRaises(InvalidStockLineException):
            w.post("reversal", w.line(-9, -90), reason="x", reverses_id=doc.pk)

    def test_a_cost_correction_changes_only_value_and_can_be_undone(self):
        w = self.w
        w.receive(10, 100)
        doc = w.post("cost_correction", w.line(0, 25), reason="invoice")
        self.assertEqual(self.cost(), (D(10), D(125)))
        self.reverse(doc)
        self.assertEqual(self.cost(), (D(10), D(100)))
        with self.assertRaises(InvalidStockLineException):
            w.post("cost_correction", w.line(1, 25), reason="invoice")


class LotTests(Base):
    """Following a lot and valuing stock are two different things."""

    def test_lots_never_change_the_value(self):
        w = self.w
        meat = w.item("meat", tracking="lot")
        old, new = (StockLot.objects.create(item=meat, lot_no=n) for n in ("A", "B"))
        w.receive(10, 1000, item=meat, lot=old)
        w.receive(10, 3000, item=meat, lot=new)
        # The cheap lot leaves at the average of both.
        w.post("consumption", w.line(-5, -1000, item=meat, lot=old))
        self.assertEqual(self.cost(meat), (D(15), D(3000)))
        self.assertEqual({b.lot_id: b.qty for b in StockBalance.objects.filter(item=meat)}, {old.pk: D(5), new.pk: D(10)})
        before = self.cost(meat)
        doc = w.receive(1, 1, item=w.flour)
        StockLotLink.objects.create(parent=old, child=new, document=doc, qty=D(1))
        self.assertEqual(self.cost(meat), before)
        self.assertFalse([f.name for m in (StockLot, StockLotLink) for f in m._meta.get_fields()
                          if any(word in f.name for word in ("cost", "value", "price"))])

    def test_the_lot_must_fit(self):
        w = self.w
        meat, fish = w.item("meat", tracking="lot"), w.item("fish", tracking="lot")
        lot = StockLot.objects.create(item=fish, lot_no="A")
        for line in (w.line(1, 1, item=meat), w.line(1, 1, item=meat, lot=lot), w.line(1, 1, lot=lot)):
            with self.assertRaises(InvalidStockLineException):
                w.post("receipt", line)


class DiscrepancyTests(Base):
    def setUp(self):
        super().setUp()
        self.w.receive(20, 200)
        self.w.post("count_adjust", self.w.line(-3, -30), reason="weekly count")
        self.row = StockDiscrepancy.objects.get()

    def explain(self, finding, qty, reason="checked", user=None):
        w = self.w
        return discrepancies.explain(user=user or w.owner, tenant_id=w.tenant.pk, site_id=w.site.pk,
                                     discrepancy_id=self.row.pk, finding=finding, qty=D(qty), reason=reason)

    def test_the_cause_starts_unknown(self):
        self.assertEqual((self.row.status, self.row.unexplained_qty), ("open", D(-3)))
        self.assertEqual(StockMove.objects.filter(qty__lt=0).get().kind, "count_difference")

    def test_explained_step_by_step_with_history(self):
        cost = self.cost()
        found = self.explain("consumption", -2)
        self.row.refresh_from_db()
        self.assertEqual((self.row.status, self.row.unexplained_qty), ("open", D(-1)))
        self.explain("shortage", -1)
        self.row.refresh_from_db()
        self.assertEqual(self.row.status, "explained")
        w = self.w
        discrepancies.withdraw(user=w.owner, tenant_id=w.tenant.pk, site_id=w.site.pk, discrepancy_id=self.row.pk,
                               finding_id=found.pk, reason="was wrong")
        self.row.refresh_from_db()
        self.assertEqual((self.row.status, self.row.unexplained_qty), ("open", D(-2)))
        self.assertEqual(self.row.findings.count(), 3)
        self.assertEqual(self.cost(), cost)

    def test_only_what_fits(self):
        for finding, qty in (("consumption", 1), ("waste", -4), ("withdrawn", -1), ("theft", -1)):
            with self.assertRaises(DiscrepancyException):
                self.explain(finding, qty)
        with self.assertRaises(ReasonRequiredException):
            self.explain("waste", -1, reason="  ")
        keeper, _ = self.w.staff("storekeeper")
        with self.assertRaises(PermissionDeniedException):
            self.explain("waste", -1, user=keeper)


class ApprovalTests(Base):
    def setUp(self):
        super().setUp()
        self.w.receive(100, 1000)
        self.keeper, _ = self.w.staff("storekeeper")
        self.manager, _ = self.w.staff("manager")

    def waste(self, qty=-5, value=-50, **kw):
        return self.w.draft("waste", self.w.line(qty, value), reason="spoiled", **kw)

    def go(self, draft, user=None):
        return ledger.post(user=user or self.keeper, draft=draft, key=uuid.uuid4().hex)

    def decide(self, request, user, approve=True, note="no"):
        return approvals.decide(user=user, tenant_id=self.w.tenant.pk, request_id=request.pk, approve=approve, note=note)

    def test_without_limits_everything_sensitive_asks(self):
        draft = self.waste()
        with self.assertRaises(ApprovalRequiredException):
            self.go(draft)
        request = ledger.ask_approval(user=self.keeper, draft=draft)
        with self.assertRaises(ApprovalRequiredException):
            self.go(draft)
        self.decide(request, self.manager)
        doc = self.go(draft)
        self.assertEqual((doc.approved_by, doc.posted_by), (self.manager, self.keeper))
        request.refresh_from_db()
        self.assertEqual(request.status, "used")
        self.assertEqual(BusinessAudit.objects.get(object_id=str(doc.pk)).approved_by, self.manager)

    def test_small_waste_at_once_large_waste_asks(self):
        self.w.limit("inventory.waste", "review")
        self.w.limit("inventory.waste", "before", min_value=100)
        self.assertTrue(self.go(self.waste()).needs_review)
        with self.assertRaises(ApprovalRequiredException):
            self.go(self.waste(-10, -100))
        unknown = self.w.draft("waste", self.w.line(-1, 0, cost_state="missing"), reason="spoiled")
        with self.assertRaises(ApprovalRequiredException):
            self.go(unknown)

    def test_an_approval_is_for_exactly_what_was_asked(self):
        draft = self.waste()
        self.decide(ledger.ask_approval(user=self.keeper, draft=draft), self.manager)
        with self.assertRaises(ApprovalRequiredException):
            self.go(self.waste(-6, -60, id=draft.id))

    def test_nobody_approves_their_own_except_the_owner(self):
        from bizcore.errors import SelfApprovalException

        draft = self.waste()
        request = ledger.ask_approval(user=self.manager, draft=draft)
        with self.assertRaises(SelfApprovalException):
            self.decide(request, self.manager)
        with self.assertRaises(PermissionDeniedException):
            self.decide(request, self.keeper)
        doc = self.go(self.waste(), user=self.w.owner)
        self.assertEqual(doc.approved_by, self.w.owner)

    def test_two_people_when_the_owner_says_so(self):
        self.w.limit("inventory.waste", "before", count=2)
        second, _ = self.w.staff("inventory_manager")
        draft = self.waste()
        request = ledger.ask_approval(user=self.keeper, draft=draft)
        self.decide(request, self.manager)
        self.decide(request, self.manager)  # sent twice, counted once
        with self.assertRaises(ApprovalRequiredException):
            self.go(draft)
        self.decide(request, second)
        self.go(draft)

    def test_rejected(self):
        from bizcore.errors import ApprovalClosedException

        draft = self.waste()
        request = ledger.ask_approval(user=self.keeper, draft=draft)
        self.decide(request, self.manager, approve=False)
        with self.assertRaises(ApprovalClosedException):
            self.decide(request, self.w.owner)
        with self.assertRaises(ApprovalRequiredException):
            self.go(draft)


@pg
class DatabaseRulesTests(Base):
    """The same rules when someone goes around the code."""

    def refused(self, sql, *args, why=""):
        with self.assertRaisesRegex(IntegrityError, why), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, args)
            cursor.execute("set constraints all immediate")

    def test_posted_records_are_fixed(self):
        w = self.w
        doc = w.receive(5, 50)
        self.refused("update stock_move set qty = 6", why="stock_move")
        self.refused("delete from stock_move", why="stock_move")
        self.refused("update stock_document set reason = 'x'", why="never changed")
        self.refused("delete from stock_document", why="never changed")
        w.post("waste", w.line(-1, -10), reason="spoiled")
        self.refused("update biz_audit set reason = 'x'", why="biz_audit")
        self.refused("update biz_event set type = 'x'", why="biz_event")
        self.refused("insert into stock_move (document_id, line, kind, site_id, pool_id, item_id, location_id, qty, value,"
                     " cost_state, occurred_at, posted_at) select document_id, 9, kind, site_id, pool_id, item_id,"
                     " location_id, qty, value, cost_state, occurred_at, posted_at from stock_move limit 1", why="no more moves")
        with self.assertRaises(AppendOnlyError):
            StockMove.objects.update(qty=1)
        with self.assertRaises(AppendOnlyError):
            doc.moves.get().delete()

    def raw_move(self, doc, i, qty, value, **kw):
        w = self.w
        values = dict(document=doc, line=i, kind="transfer", site=w.site, pool=w.pool, item=w.flour, location=w.store,
                      qty=D(qty), value=D(value), occurred_at=doc.occurred_at, posted_at=doc.occurred_at) | kw
        return StockMove.objects.create(**values)

    def raw_doc(self, **kw):
        w, draft = self.w, self.w.draft("receipt")
        return StockDocument.objects.create(**(dict(
            tenant=w.tenant, site=w.site, type="internal_transfer", occurred_at=draft.occurred_at, created_by=w.owner) | kw))

    def finish(self, doc):
        doc.status, doc.number, doc.posted_at, doc.posted_by = "posted", 99, doc.occurred_at, self.w.owner
        doc.save()

    def check(self, build, why):
        with self.assertRaisesRegex(IntegrityError, why), transaction.atomic():
            build()
            with connection.cursor() as cursor:
                cursor.execute("set constraints all immediate")

    def test_uneven_transfer(self):
        def build():
            doc = self.raw_doc()
            self.raw_move(doc, 1, 5, 50)
            self.raw_move(doc, 2, -5, -49, location=self.w.kitchen)
            self.finish(doc)
        self.check(build, "adds up to nothing")

    def test_wrong_reversal(self):
        w = self.w
        original = w.receive(5, 50)
        def build():
            doc = self.raw_doc(type="reversal", reverses=original, reason="x")
            self.raw_move(doc, 1, -4, -50, kind="receipt", reverses=original.moves.get())
            self.finish(doc)
        self.check(build, "undoes its document")

    def test_moves_without_a_posted_document(self):
        self.check(lambda: self.raw_move(self.raw_doc(), 1, 5, 50), "belong to a posted")

    def test_empty_document(self):
        self.check(lambda: self.finish(self.raw_doc()), "has moves")

    def test_two_businesses_never_mix(self):
        other = World()
        for change, why in (({"item": other.flour}, "two businesses"), ({"location": other.store}, "another site"),
                            ({"site": other.site}, "two businesses"), ({"pool": other.pool}, "another pool")):
            self.check(lambda c=change: self.raw_move(self.raw_doc(), 1, 5, 50, **c), why)
        self.check(lambda: self.raw_doc(site=other.site), "another business")
        self.check(lambda: StockSite.objects.create(tenant=self.w.tenant, kind="central", pool=other.pool, name="x"),
                   "another business")
        self.check(lambda: StockSite.objects.create(tenant=self.w.tenant, kind="branch", branch=other.branch,
                                                    pool=self.w.pool, name="x"), "another business")
        self.check(lambda: StorageLocation.objects.create(site=self.w.site, parent=other.store, name="x"),
                   "another site")

    def test_fixed_after_the_first_move(self):
        w = self.w
        type(w.pool).objects.update(currency="USD")  # still free
        type(w.pool).objects.update(currency="IRT")
        w.receive(5, 50)
        self.refused("update stock_valuation_pool set currency = 'USD'", why="keeps its company")
        self.refused("update stock_item set base_unit = 'ml'", why="keeps its unit")
        other = w.make_pool("Other")
        self.refused("update stock_site set pool_id = %s", other.pk, why="keeps its pool")

    def test_a_branch_with_stock_cannot_be_deleted(self):
        from django.db.models import ProtectedError

        with self.assertRaises(ProtectedError):
            self.w.branch.delete()


class IsolationTests(Base):
    def test_ids_of_another_business(self):
        w, other = self.w, World()
        with self.assertRaises(SiteNotFoundException):
            w.post("receipt", w.line(1, 1), site=other.site)
        for line in (w.line(1, 1, item=other.flour), w.line(1, 1, at=other.store)):
            with self.assertRaises(InvalidStockLineException):
                w.post("receipt", line)
        with self.assertRaises(PermissionDeniedException):
            other.post("receipt", other.line(1, 1), user=w.owner)

    def test_a_transfer_needs_rights_at_both_ends(self):
        w = self.w
        w.receive(10, 100)
        _, main = w.central(pool=w.pool)
        keeper, _ = w.staff("storekeeper")
        with self.assertRaises(PermissionDeniedException):
            w.post("internal_transfer", w.line(-3, -30), w.line(3, 30, at=main), user=keeper)
