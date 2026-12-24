"""Giving money back needs payments.refund, on every way there is."""
import uuid
from decimal import Decimal as D
from unittest import skipUnless
from unittest.mock import patch

from django.core.cache import cache
from django.db import IntegrityError, connection, transaction

from access.models import Permission, PermissionOverride, StaffAssignment, StaffMembership
from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership
from access.tests.helpers import make_user as new_user
from orders.models import Order, OrderRefund, OrderStatus, PaymentStatus
from orders.services import payments
from orders.tests import test_payments
from wallet.models import LedgerTransaction, TransactionKind
from wallet.services import refund_order
from wallet.tests.test_wallet import fund

Base = test_payments.PaymentTests.__base__  # its helpers: an order, a purse, the till


class RefundCase(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        fund(self.customer, "500000")
        self.cashier, self.manager = self.staff("cashier"), self.staff("manager")

    def by_name(self, user, branch=None, by=None, allowed=True):
        member = StaffMembership.objects.get(user=user)
        res = self.client_for(by or self.owner).put(
            f"/api/authorization/tenants/{self.tenant.pk}/memberships/{member.pk}/branch-permissions/",
            {"permission": "payments.refund", "branch_id": str((branch or self.branch).pk), "allowed": allowed}, format="json")
        return res.status_code

    def give_back(self, user, order, **body):
        return self.client_for(user).post(f"/api/orders/console-orders/{order.id}/refunds/", {
            "reason": "quality", "idempotency_key": uuid.uuid4().hex, **body}, format="json").status_code

    def cancel_as(self, user, order):
        order = self.bll.update_order_status(user=user, public_id=order.id, new_status=OrderStatus.CANCELLED)
        return Order.objects.get(pk=order.pk)

    def returned(self):
        return LedgerTransaction.objects.filter(kind=TransactionKind.ORDER_REFUND).count()


class RefundPermissionTests(RefundCase):
    def test_no_role_brings_it(self):
        order = self.take(paid=True)
        for role in ("admin", "cashier", "manager", "waiter", "kitchen", "marketing", "support", "storekeeper", "inventory_manager"):
            user = self.staff(role)
            self.assertFalse(payments.may_refund(user, self.branch), role)
            self.assertEqual(self.give_back(user, order), 403, role)
            self.assertEqual(self.give_back(user, order, amount="1000"), 403, role)
        self.assertEqual(OrderRefund.objects.count(), 0)

    def test_part_and_whole_with_the_permission(self):
        self.by_name(self.cashier)
        for order, wallet in ((self.order(), True), (self.take(paid=True), False)):
            self.assertEqual(self.give_back(self.cashier, order, amount="50000"), 200)
            order = Order.objects.get(pk=order.pk)
            self.assertEqual((order.refunded_amount, order.payment_status), (D("50000"), PaymentStatus.PAID))
            self.assertEqual(self.give_back(self.cashier, order), 200)
            order.refresh_from_db()
            self.assertEqual((order.refunded_amount, order.payment_status), (D("200000"), PaymentStatus.REFUNDED))
            self.assertEqual(self.give_back(self.cashier, order, amount="1"), 400)
            self.assertEqual(set(OrderRefund.objects.filter(order=order).values_list("refunded_by", flat=True)), {self.cashier.pk})
        self.assertEqual((self.purse(), self.returned()), (D("500000"), 2))
        self.assertHealthy()

    def test_cancelling_a_wallet_order_is_no_way_around(self):
        """Also from "confirmed" and "ready"; the money stays, marked as owed."""
        for user in (self.cashier, self.manager, self.staff("admin")):
            for steps in ((), (OrderStatus.CONFIRMED,), (OrderStatus.CONFIRMED, OrderStatus.PREPARING, OrderStatus.READY)):
                before = (self.purse(), self.returned())
                order = self.order()
                for step in steps:
                    self.bll.update_order_status(user=self.owner, public_id=order.id, new_status=step)
                order = self.cancel_as(user, order)
                self.assertEqual((order.status, order.payment_status), (OrderStatus.CANCELLED, PaymentStatus.PAID))
                self.assertEqual((order.refund_due_amount, order.refunded_amount), (D("200000"), 0))
                self.assertEqual((self.purse(), self.returned()), (before[0] - D("200000"), before[1]))
                self.assertEqual(self.give_back(user, order, reason="cancelled"), 403)
                self.assertEqual(self.give_back(self.owner, order, reason="cancelled"), 200)
                order.refresh_from_db()
                self.assertEqual((order.refund_due_amount, self.purse()), (0, before[0]))
        self.assertHealthy()

    def test_cancelling_with_the_permission_gives_it_back(self):
        self.by_name(self.cashier)
        order = self.cancel_as(self.cashier, self.order())
        self.assertEqual((order.payment_status, order.refund_due_amount, self.purse()), (PaymentStatus.REFUNDED, 0, D("500000")))
        self.assertEqual(OrderRefund.objects.get().refunded_by, self.cashier)
        self.assertHealthy()

    def test_cancelling_after_a_part_went_back(self):
        order = self.order()
        self.assertEqual(self.give_back(self.owner, order, amount="50000"), 200)
        order = self.cancel_as(self.manager, order)
        self.assertEqual((order.refund_due_amount, self.purse()), (D("150000"), D("350000")))
        self.assertHealthy()

    def test_customer_and_unaccepted_orders_get_it_at_once(self):
        """Nobody on the staff decides here."""
        self.bll.cancel_order(customer=self.customer, public_id=self.order().id)
        self.assertEqual(self.purse(), D("500000"))
        self.assertTrue(self.bll.auto_cancel_unaccepted(order_id=self.order().id, minutes=30))
        self.assertEqual(self.purse(), D("500000"))

    def test_the_admin_site(self):
        helper = new_user(is_staff=True)
        order = self.bll.admin_cancel_order(order=self.order(), actor=helper)
        self.assertEqual((order.refund_due_amount, self.purse()), (D("200000"), D("300000")))
        root = new_user(is_superuser=True)
        self.bll.admin_cancel_order(order=self.order(), actor=root)
        self.assertEqual((self.purse(), OrderRefund.objects.get().refunded_by), (D("300000"), root))

    def test_taken_away_is_gone_at_once(self):
        """Every way of taking it away, with a cache that still knows the old answer."""
        order = self.order()
        member = StaffMembership.objects.get(user=self.cashier)
        base = f"/api/authorization/tenants/{self.tenant.pk}/"
        boss = self.client_for(self.owner)

        def allowed():
            return self.give_back(self.cashier, order, amount="1000") == 200

        self.assertEqual(self.by_name(self.cashier), 200)
        self.assertTrue(allowed())
        self.assertEqual(self.by_name(self.cashier, allowed=False), 200)
        self.assertFalse(allowed())
        self.by_name(self.cashier)
        self.assertTrue(allowed())
        refusal = boss.post(f"{base}memberships/{member.pk}/permission-overrides/", {
            "permission_id": str(Permission.objects.get(slug="payments.refund").pk), "effect": "deny"}, format="json")
        self.assertEqual(refusal.status_code, 201)
        self.assertFalse(allowed())
        self.assertEqual(self.by_name(self.cashier), 400)  # the refusal goes first
        path = f"{base}memberships/{member.pk}/permission-overrides/{refusal.json()['id']}/"
        self.assertEqual(boss.patch(path, {"effect": "allow"}, format="json").status_code, 400)
        self.assertEqual(boss.delete(path).status_code, 204)
        for status, expected in (("suspended", False), ("active", True)):
            boss.patch(f"{base}staff-memberships/{member.pk}/", {"status": status}, format="json")
            self.assertEqual(allowed(), expected)
        boss.delete(f"{base}staff-assignments/{StaffAssignment.objects.get(membership=member).pk}/")
        self.assertFalse(allowed())
        order = self.cancel_as(self.owner, order)
        self.assertEqual(order.refunded_amount, D("200000"))


@skipUnless(connection.vendor == "postgresql", "the guard is a PostgreSQL trigger")
class DatabaseGuardTests(RefundCase):
    """A version of the code that does not ask, as the one before this did when
    staff cancelled a paid order."""

    def cancel_without_asking(self, user, order):
        with patch.object(payments, "may_refund", return_value=True):
            return self.cancel_as(user, order)

    def test_the_database_refuses_who_may_not(self):
        fund(self.customer, "400000")
        admin = self.staff("admin")
        for user in (admin, self.cashier, self.manager):
            for order in (self.order(), self.take(paid=True)):
                before = (self.purse(), self.returned())
                with self.assertRaises(IntegrityError), transaction.atomic():
                    self.cancel_without_asking(user, order)
                if order.payment_method == "wallet":  # the wallet by itself, too
                    with self.assertRaises(IntegrityError), transaction.atomic():
                        refund_order(order, actor=user)
                order.refresh_from_db()
                self.assertNotEqual(order.status, OrderStatus.CANCELLED)
                self.assertEqual((self.purse(), self.returned(), order.refunded_amount), (*before, 0))
        self.assertHealthy()

    def test_and_lets_through_who_may(self):
        self.by_name(self.cashier)
        for user in (self.cashier, self.owner, new_user(is_superuser=True)):
            for order in (self.order(), self.take(paid=True)):
                self.assertEqual(self.cancel_without_asking(user, order).refunded_amount, D("200000"))
        self.by_name(self.cashier, allowed=False)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.cancel_without_asking(self.cashier, self.order())

    def test_the_django_admin_of_an_older_version(self):
        """It cancelled without saying who did."""
        order = self.order()
        with patch.object(payments, "methods_to_refund", return_value=("wallet",)):
            with self.assertRaises(IntegrityError), transaction.atomic():
                self.bll.admin_cancel_order(order=order)
        order.refresh_from_db()
        self.assertEqual((order.status, self.purse()), (OrderStatus.PENDING, D("300000")))

    def test_what_went_back_before_is_still_recorded(self):
        """The rows for old orders name whoever gave the money back then."""
        self.by_name(self.cashier)
        order = self.order()
        refund_order(order, actor=self.cashier)  # only the wallet, as before there were refund rows
        self.by_name(self.cashier, allowed=False)
        order.refresh_from_db()
        payments.ensure_recorded(order)
        self.assertEqual(OrderRefund.objects.get(order=order).refunded_by, self.cashier)
        self.assertHealthy()

    def test_another_branch_and_a_refusal(self):
        other = make_branch(self.tenant)
        create_canonical_assignment(membership=StaffMembership.objects.get(user=self.cashier), role=get_role("waiter"), branch=other)
        self.assertEqual(self.by_name(self.cashier, other), 200)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.cancel_without_asking(self.cashier, self.order())
        self.by_name(self.cashier)
        PermissionOverride.objects.create(
            membership=StaffMembership.objects.get(user=self.cashier), effect="deny", created_by=self.owner,
            permission=Permission.objects.get(slug="payments.refund"))
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.cancel_without_asking(self.cashier, self.order())


class RefundsDueTests(RefundCase):
    """Cancelled, and the money still has to go back: visible, countable, apart
    from revenue and from what went back."""

    def due(self, user=None, **query):
        return self.client_for(user or self.owner).get(f"/api/orders/console-orders/tenants/{self.tenant.pk}/refunds-due/", query)

    def money(self):
        res = self.client_for(self.owner).get("/api/admin/analytics/summary/", {"tenantId": str(self.tenant.pk)})
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def test_the_three_amounts_stay_apart(self):
        kept = self.order()                                     # 200000 revenue
        returned = self.cancel_as(self.owner, self.order())     # went back at once
        waiting = self.cancel_as(self.cashier, self.order())    # nobody has given it back
        self.assertEqual([o.refund_state for o in (kept, returned, waiting)], ["", "done", "due"])
        body = self.money()
        self.assertEqual((body["totalRevenue"], body["money"]["collected"], body["money"]["refunded"]), (200000, 600000, 200000))
        self.assertEqual((body["money"]["refundDue"], body["money"]["refundDueOrders"]), (200000, 1))
        self.assertEqual(self.give_back(self.owner, waiting, amount="50000", reason="cancelled"), 200)
        waiting.refresh_from_db()
        body = self.money()
        self.assertEqual((waiting.refund_state, body["money"]["refundDue"], body["money"]["refunded"]), ("partly_due", 150000, 250000))
        self.assertEqual(self.give_back(self.owner, waiting, reason="cancelled"), 200)
        waiting.refresh_from_db()
        body = self.money()
        self.assertEqual((waiting.refund_state, body["money"]["refundDue"], body["money"]["refunded"]), ("done", 0, 400000))
        self.assertEqual(body["totalRevenue"], 200000)

    def test_the_list_to_follow_up(self):
        self.order()
        waiting = [self.cancel_as(self.manager, self.order()), self.cancel_as(self.manager, self.take(paid=True))]
        body = self.due().json()
        self.assertEqual((body["orders"], [D(t["amount"]) for t in body["totals"]]), (2, [D("400000")]))
        self.assertTrue(body["oldest"] and body["branches"][0]["can_refund"])
        self.assertFalse(self.due(self.manager).json()["branches"][0]["can_refund"])
        path = f"/api/orders/console-orders/tenants/{self.tenant.pk}/branches/"
        for at in (path, f"{path}{self.branch.pk}/"):  # all branches, and one
            rows = self.client_for(self.owner).get(at, {"refund_due": "1"}).json()["results"]
            self.assertEqual({r["id"] for r in rows}, {str(o.pk) for o in waiting})
        self.assertEqual({(r["refund_state"], D(r["refund_due_amount"])) for r in rows}, {("due", D("200000"))})
        detail = f"/api/orders/console-orders/{waiting[0].pk}/"
        self.assertTrue(self.client_for(self.owner).get(detail).json()["can_refund"])
        self.assertFalse(self.client_for(self.manager).get(detail).json()["can_refund"])
        for order in waiting:
            self.assertEqual(self.give_back(self.owner, order, reason="cancelled"), 200)
        self.assertEqual((self.due().json()["orders"], self.due().json()["totals"]), (0, []))

    def test_only_what_they_may_see(self):
        self.cancel_as(self.manager, self.order())
        other = make_branch(self.tenant)
        far = new_user()
        create_canonical_assignment(membership=make_membership(user=far, tenant=self.tenant), role=get_role("cashier"), branch=other)
        self.assertEqual(self.due(far).json()["orders"], 0)
        self.assertEqual(self.due(far, branch_id=str(self.branch.pk)).status_code, 403)
        self.assertEqual(self.due(new_user()).status_code, 403)

    def test_sql_and_python_agree_also_for_old_orders(self):
        """Marked paid before payments were recorded; paid in part; not paid; no price."""
        from django.db.models import Sum

        from orders.services.refunds_due import DUE_AMOUNT, REFUND_DUE

        order = self.cancel_as(self.manager, self.order())
        for paid, back, status in (("200000", 0, "paid"), (0, 0, "paid"), ("70000", 0, "pending"), (0, 0, "pending"),
                                   ("200000", "200000", "refunded"), ("200000", "1", "paid"), (0, 0, "refunded")):
            for total in ("200000", "0"):
                Order.objects.filter(pk=order.pk).update(paid_amount=paid, refunded_amount=back, payment_status=status, total=total)
                order.refresh_from_db()
                found = Order.objects.filter(REFUND_DUE).aggregate(n=Sum(DUE_AMOUNT))["n"] or 0
                self.assertEqual(found, order.refund_due_amount, (paid, back, status, total))
