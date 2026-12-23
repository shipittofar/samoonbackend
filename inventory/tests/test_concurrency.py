"""Many people at the same moment, on real connections with real locks."""
import threading
import uuid
from unittest import skipUnless

from django.db import connection, connections, transaction
from django.test import TransactionTestCase

from bizcore.errors import ApprovalClosedException, ModuleOffException, VersionConflictException
from bizcore.models import BusinessModule, DomainEvent
from bizcore.services import approvals, modules
from inventory.errors import AlreadyReversedException, StockBusyException, StockInsufficientException
from inventory.models import StockCost, StockDocument
from inventory.services import ledger, verify
from inventory.tests.helpers import D, World


@skipUnless(connection.vendor == "postgresql", "needs real row locks")
class SameMomentTests(TransactionTestCase):
    # Roles and permissions come from migrations; keep them for the next test.
    serialized_rollback = True

    def setUp(self):
        self.w = World()

    def tearDown(self):
        self.assertEqual(verify.problems(), [])

    def together(self, *calls):
        gate, answers = threading.Barrier(len(calls)), [None] * len(calls)

        def run(i, call):
            try:
                connection.ensure_connection()
                gate.wait(20)
                answers[i] = call()
            except Exception as exc:  # noqa: BLE001 — the assertions look at it
                answers[i] = exc
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run, args=x) for x in enumerate(calls)]
        [t.start() for t in threads]
        [t.join(60) for t in threads]
        self.assertFalse(any(t.is_alive() for t in threads), "stuck")
        return answers

    def kinds(self, answers):
        return sorted(type(a).__name__ for a in answers)

    def test_fifty_people_thirty_pieces(self):
        w = self.w
        w.receive(30, 300)
        answers = self.together(*[lambda: w.post("consumption", w.line(-1, -10)) for _ in range(50)])
        docs = [a for a in answers if isinstance(a, StockDocument)]
        self.assertEqual(self.kinds(answers), ["StockDocument"] * 30 + ["StockInsufficientException"] * 20)
        self.assertEqual(sorted(d.number for d in docs), list(range(1, 31)))  # no gaps, no doubles
        self.assertEqual(StockCost.objects.get().qty, 0)

    def test_the_same_request_twenty_times(self):
        w = self.w
        draft = w.draft("receipt", w.line(5, 50))
        answers = self.together(*[lambda: ledger.post(user=w.owner, draft=draft, key="same")] * 20)
        self.assertEqual({a.pk for a in answers}, {draft.id})
        self.assertEqual((StockCost.objects.get().qty, DomainEvent.objects.count()), (D(5), 1))

    def test_opposite_orders_do_not_block_each_other(self):
        w = self.w
        sugar = w.item("sugar")
        w.receive(100, 100)
        w.receive(100, 100, item=sugar)
        a = lambda: w.post("consumption", w.line(-1, -1), w.line(-1, -1, item=sugar))
        b = lambda: w.post("consumption", w.line(-1, -1, item=sugar), w.line(-1, -1))
        there = lambda: w.post("internal_transfer", w.line(-1, -1), w.line(1, 1, at=w.kitchen))
        self.assertEqual(self.kinds(self.together(*[a, b, there] * 8)), ["StockDocument"] * 24)

    def test_reversed_by_two_people(self):
        w = self.w
        doc = w.receive(5, 50)
        go = lambda: ledger.post(user=w.owner, draft=ledger.reversal_of(doc, reason="x"), key=uuid.uuid4().hex)
        self.assertEqual(self.kinds(self.together(go, go, go)), ["AlreadyReversedException"] * 2 + ["StockDocument"])

    def test_one_approval_is_spent_once(self):
        w = self.w
        w.receive(10, 100)
        keeper, _ = w.staff("storekeeper")
        draft = w.draft("waste", w.line(-1, -10), reason="spoiled")
        request = ledger.ask_approval(user=keeper, draft=draft)
        approvals.decide(user=w.owner, tenant_id=w.tenant.pk, request_id=request.pk, approve=True)
        answers = self.together(*[lambda: ledger.post(user=keeper, draft=draft, key=uuid.uuid4().hex)] * 5)
        self.assertEqual(sum(isinstance(a, StockDocument) for a in answers), 1, answers)

    def test_approved_and_rejected_together(self):
        w = self.w
        keeper, _ = w.staff("storekeeper")
        one, _ = w.staff("manager")
        two, _ = w.staff("inventory_manager")
        request = ledger.ask_approval(user=keeper, draft=w.draft("waste", w.line(-1, -10), reason="spoiled"))
        say = lambda user, yes: lambda: approvals.decide(
            user=user, tenant_id=w.tenant.pk, request_id=request.pk, approve=yes, note="n")
        self.assertEqual(self.kinds(self.together(say(one, True), say(two, False))),
                         ["ApprovalClosedException", "ApprovalRequest"])

    def test_two_people_switch_the_module(self):
        w = self.w
        go = lambda: modules.set_status(user=w.owner, tenant_id=w.tenant.pk, module="inventory", status="paused",
                                        reason="stocktaking", version=0, key=uuid.uuid4().hex)
        self.assertEqual(self.kinds(self.together(go, go)), ["BusinessModule", "VersionConflictException"])

    def test_switching_off_waits_for_work_in_progress(self):
        w = self.w
        started, finish, order = threading.Event(), threading.Event(), []

        def working():
            with transaction.atomic():
                w.receive(5, 50)
                started.set()
                finish.wait(20)
                order.append("receipt")

        def pausing():
            started.wait(20)
            threading.Timer(0.7, finish.set).start()
            modules.set_status(user=w.owner, tenant_id=w.tenant.pk, module="inventory", status="paused",
                               reason="x", version=0, key="p")
            order.append("pause")

        self.together(working, pausing)
        self.assertEqual(order, ["receipt", "pause"])
        self.assertEqual(BusinessModule.objects.get().status, "paused")
        with self.assertRaises(ModuleOffException):
            w.receive(1, 1)

    def test_a_long_wait_ends_with_a_clear_answer(self):
        w = self.w
        w.receive(5, 50)
        locked, done = threading.Event(), threading.Event()

        def holding():
            with transaction.atomic():
                list(StockCost.objects.select_for_update())
                locked.set()
                done.wait(20)

        def waiting():
            locked.wait(20)
            try:
                return w.receive(1, 10)
            finally:
                done.set()

        _, answer = self.together(holding, waiting)
        self.assertIsInstance(answer, StockBusyException)
        self.assertEqual(StockCost.objects.get().qty, 5)
