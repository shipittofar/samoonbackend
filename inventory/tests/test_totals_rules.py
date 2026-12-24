"""Totals and differences against direct SQL. The normal way is in test_ledger."""
from unittest import skipUnless

from django.db import IntegrityError, connection, transaction
from django.test import TestCase

from inventory.models import StockBalance, StockCost, StockDiscrepancy
from inventory.services import discrepancies, verify
from inventory.tests.helpers import D, World


@skipUnless(connection.vendor == "postgresql", "rules kept by PostgreSQL")
class TotalsTests(TestCase):
    def setUp(self):
        self.w = w = World()
        w.receive(20, 200)
        w.post("count_adjust", w.line(-3, -30), reason="weekly count")
        self.row = StockDiscrepancy.objects.get()

    def tearDown(self):
        self.assertEqual(verify.problems(), [])

    def refused(self, sql, *args, why):
        with self.assertRaisesRegex(IntegrityError, why), transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(sql, args)
            cursor.execute("set constraints all immediate")

    def test_totals_follow_from_the_moves(self):
        for table, columns in (("stock_balance", ("qty",)), ("stock_cost", ("qty", "value"))):
            for column in columns:
                self.refused(f"update {table} set {column} = {column} + 1", why="follows from the moves")
            self.refused(f"delete from {table}", why="not deleted")
        self.refused("update stock_balance set location_id = %s", self.w.kitchen.pk, why="stays with its item")
        self.refused("update stock_cost set item_id = %s", self.w.item("sugar").pk, why="stays with its item")
        self.refused("insert into stock_balance (location_id, item_id, qty) values (%s, %s, 5)", self.w.kitchen.pk,
                     self.w.flour.pk, why="follows from the moves")
        self.refused("insert into stock_cost (pool_id, item_id, qty, value) values (%s, %s, 5, 5)", self.w.pool.pk,
                     self.w.item("salt").pk, why="follows from the moves")

    def test_a_wrong_total_can_be_rebuilt(self):
        with connection.cursor() as cursor:  # as if damaged before these rules existed
            cursor.execute("set constraints all immediate")
            cursor.execute("alter table stock_cost disable trigger stock_cost_check")
            cursor.execute("update stock_cost set qty = 99")
            cursor.execute("alter table stock_cost enable trigger stock_cost_check")
        self.assertEqual(len(verify.problems()), 1)
        self.refused("update stock_cost set qty = 98", why="follows from the moves")
        StockCost.objects.update(qty=17)

    def test_differences(self):
        for change in ("qty = -1", "site_id = gen_random_uuid()", "created_at = now() + interval '1 day'"):
            self.refused(f"update stock_discrepancy set {change}", why="as the count found it")
        for change in ("unexplained_qty = 0, status = 'explained'", "unexplained_qty = -1", "status = 'explained'"):
            self.refused(f"update stock_discrepancy set {change}", why="only findings explain")
        self.refused("delete from stock_discrepancy", why="never deleted")
        self.refused("insert into stock_discrepancy_finding (discrepancy_id, finding, qty, reason, created_by_id, created_at)"
                     " values (%s, 'waste', -1, 'x', %s, now())", self.row.pk, self.w.owner.pk, why="left unexplained")
        self.refused("insert into stock_discrepancy (id, site_id, move_id, status, qty, unexplained_qty, created_at)"
                     " select gen_random_uuid(), site_id, min(id), 'open', 20, 20, now() from stock_move group by site_id",
                     why="starts unexplained")

    def test_the_normal_way_still_works(self):
        w = self.w
        ids = dict(tenant_id=w.tenant.pk, site_id=w.site.pk, discrepancy_id=self.row.pk)
        found = discrepancies.explain(user=w.owner, finding="waste", qty=D(-3), reason="seen", **ids)
        discrepancies.withdraw(user=w.owner, finding_id=found.pk, reason="was wrong", **ids)
        w.post("internal_transfer", w.line(-2, -20), w.line(2, 20, at=w.kitchen))
        with connection.cursor() as cursor:
            cursor.execute("set constraints all immediate")
        self.assertEqual({b.qty for b in StockBalance.objects.all()}, {D(15), D(2)})
