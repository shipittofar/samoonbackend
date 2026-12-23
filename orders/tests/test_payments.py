"""Money for orders: payments, refunds, cancellations, once-only requests and
the rules for sizes and options."""
import uuid
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.utils import timezone

from access.tests.helpers import create_canonical_assignment, get_role, make_membership
from access.tests.helpers import make_user as staff_user
from loyalty.models import LoyaltyAccount, LoyaltyProgram
from menu.models import Extra, ExtraGroup, MenuItem, MenuItemExtra, MenuItemExtraGroup
from orders.models import (
    AppendOnlyError,
    Order,
    OrderItem,
    OrderPayment,
    OrderRefund,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
)
from orders.services import payment_backfill
from settlement import services as settlement
from settlement.models import OrderSettlement
from settlement.tests.test_settlement import Base as SettlementBase
from settlement.tests.test_settlement import bal
from wallet import services as wallet
from wallet.models import AccountKind, LedgerTransaction, TransactionKind, WalletAccount
from wallet.tests.test_wallet import fund

D = Decimal


class Base(SettlementBase):
    def setUp(self):
        super().setUp()
        self.boss = self.client_for(self.owner)
        self.tea = MenuItem.objects.create(
            branch=self.branch, category=self.item.category, name="Tea", price=D("50000")
        )

    def staff(self, role):
        user = staff_user()
        create_canonical_assignment(
            membership=make_membership(user=user, tenant=self.tenant), role=get_role(role), branch=self.branch
        )
        return user

    def take(self, items=None, client=None, **body):
        res = (client or self.boss).post(
            f"/api/orders/console-orders/tenants/{self.tenant.id}/branches/{self.branch.id}/take/",
            {"order_type": "pickup", "items": items or [{"menu_item_id": str(self.item.id), "quantity": 1}], **body},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        return Order.objects.get(pk=res.json()["id"])

    def post(self, order, what, body, client=None, expect=200, key=None):
        if not body.get("preview"):
            body = {"idempotency_key": key or uuid.uuid4().hex, **body}
        res = (client or self.boss).post(f"/api/orders/console-orders/{order.id}/{what}/", body, format="json")
        self.assertEqual(res.status_code, expect, res.content)
        order.refresh_from_db()
        return res.json()

    def pay(self, order, *rows, **kw):
        return self.post(order, "payments", {"payments": [{"method": m, "amount": a} for m, a in rows]}, **kw)

    def refund(self, order, reason="customer_request", client=None, expect=200, key=None, **body):
        return self.post(order, "refunds", {"reason": reason, **body}, client=client, expect=expect, key=key)

    def cancel(self, order, user=None):
        order = self.bll.update_order_status(
            user=user or self.owner, public_id=order.id, new_status=OrderStatus.CANCELLED
        )
        return Order.objects.get(pk=order.id)

    def purse(self):
        return WalletAccount.objects.get(user=self.customer, currency="IRT").balance


class PaymentTests(Base):
    def test_split_payment_then_paid(self):
        order = self.take()
        body = self.pay(order, ("cash", "50000"))
        self.assertEqual((order.payment_status, order.paid_amount), (PaymentStatus.PENDING, D("50000")))
        self.assertEqual(body["due_amount"], "150000.00")
        body = self.pay(order, ("cash", "30000"), ("card", "120000"))
        self.assertEqual((order.payment_status, order.payment_method), (PaymentStatus.PAID, PaymentMethod.CARD))
        self.assertEqual([p["method"] for p in body["payments"]].count("cash"), 2)
        self.assertEqual(body["payments"][0]["estimated"], False)
        # Payment never moves the order along.
        self.assertEqual(order.status, OrderStatus.CONFIRMED)

    def test_refused_payments(self):
        order = self.take()
        self.pay(order, ("cash", "200000.01"), expect=400)
        self.pay(order, ("cash", "0"), expect=400)
        self.pay(order, ("wallet", "10"), expect=400)
        self.pay(order, ("cash", "10"), client=self.client_for(self.staff("kitchen")), expect=403)
        self.assertEqual(OrderPayment.objects.count(), 0)
        res = self.boss.post(f"/api/orders/console-orders/{order.id}/payments/",
                             {"payments": [{"method": "cash", "amount": "10"}]}, format="json")
        self.assertEqual(res.status_code, 400)  # a payment needs its key
        self.pay(order, ("cash", "200000"))
        self.pay(order, ("cash", "1"), expect=400)
        cancelled = self.cancel(self.take())
        self.pay(cancelled, ("cash", "1"), expect=400)

    def test_paid_button_and_taking_paid_record_who_and_when(self):
        order = self.take(paid=True, payment_method="card")
        payment = OrderPayment.objects.get(order=order)
        self.assertEqual((payment.amount, payment.method, payment.recorded_by), (D("200000"), "card", self.owner))
        self.assertAlmostEqual(payment.paid_at, timezone.now(), delta=timedelta(minutes=1))
        other = self.take()
        self.pay(other, ("cash", "80000"))
        self.assertEqual(self.boss.post(f"/api/orders/console-orders/{other.id}/paid/", {}, format="json").status_code, 200)
        self.assertEqual(self.boss.post(f"/api/orders/console-orders/{other.id}/paid/", {}, format="json").status_code, 200)
        self.assertEqual([p.amount for p in OrderPayment.objects.filter(order=other)], [D("80000"), D("120000")])

    def test_wallet_order_has_an_exact_payment(self):
        fund(self.customer, "500000")
        order = Order.objects.get(pk=self.order().pk)
        payment = OrderPayment.objects.get(order=order)
        self.assertEqual((payment.amount, payment.method, payment.estimated), (D("200000"), "wallet", False))
        self.assertIsNotNone(payment.wallet_transaction)
        self.assertEqual((order.paid_amount, order.payment_status), (D("200000"), PaymentStatus.PAID))
        self.pay(order, ("cash", "1"), expect=400)

    def test_records_cannot_be_changed_or_deleted(self):
        order = self.take(paid=True)
        self.refund(order, amount="10")
        for row in (OrderPayment.objects.get(), OrderRefund.objects.get()):
            for bad in (row.save, row.delete, type(row).objects.all().delete, lambda r=row: type(r).objects.update(amount=1)):
                with self.assertRaises(AppendOnlyError):
                    bad()

    def test_deleting_the_cashier_keeps_the_payment(self):
        order = self.take()
        cashier = staff_user()
        OrderPayment.objects.create(order=order, method="cash", amount=D("5"), recorded_by=cashier)
        cashier.delete()
        self.assertIsNone(OrderPayment.objects.get().recorded_by)

    def test_very_large_order(self):
        MenuItem.objects.filter(pk=self.item.pk).update(price=D("120000000"))
        order = self.take([{"menu_item_id": str(self.item.id), "quantity": 40}], paid=True)
        self.assertEqual((order.total, order.paid_amount), (D("4800000000"), D("4800000000")))


class RefundTests(Base):
    def test_full_refund_in_person(self):
        order = self.take(paid=True)
        self.assertEqual(self.refund(order, preview=True)["amount"], "200000.00")
        self.assertEqual(OrderRefund.objects.count(), 0)
        body = self.refund(order, note="cold")
        self.assertEqual((order.payment_status, order.refunded_amount), (PaymentStatus.REFUNDED, D("200000")))
        self.assertEqual((body["refunds"][0]["note"], body["refunds"][0]["parts"]), ("cold", [{"method": "cash", "amount": "200000.00", "moved": False}]))
        self.assertEqual(body["due_amount"], "0.00" if "." in body["due_amount"] else "0")
        self.refund(order, expect=400)
        self.boss.post(f"/api/orders/console-orders/{order.id}/paid/", {}, format="json")
        self.assertEqual(OrderPayment.objects.count(), 1)  # refunded is not "unpaid"

    def test_refund_of_dishes_with_tax_and_no_lost_cent(self):
        self.tenant.tax_percentage = D("9")
        self.tenant.save()
        MenuItem.objects.filter(pk=self.item.pk).update(price=D("33.33"))
        MenuItem.objects.filter(pk=self.tea.pk).update(price=D("10.01"))
        order = self.take([{"menu_item_id": str(self.item.id), "quantity": 3}, {"menu_item_id": str(self.tea.id), "quantity": 1}], paid=True)
        coffee, tea = order.items.get(name="Espresso"), order.items.get(name="Tea")
        first = self.refund(order, reason="wrong_item", items=[{"item_id": coffee.id, "quantity": 1}])
        self.assertEqual(order.refunded_amount, D("36.33"))  # 33.33 + 9%
        self.assertEqual({i["name"]: i["refunded_quantity"] for i in first["items"]}, {"Espresso": 1, "Tea": 0})
        self.assertEqual(order.payment_status, PaymentStatus.PAID)
        self.refund(order, items=[{"item_id": coffee.id, "quantity": 3}], expect=400)
        self.refund(order, items=[{"item_id": 999999, "quantity": 1}], expect=400)
        self.refund(order, items=[{"item_id": coffee.id, "quantity": 2}, {"item_id": tea.id, "quantity": 1}])
        self.assertEqual((order.refunded_amount, order.payment_status), (order.total, PaymentStatus.REFUNDED))

    def test_rules(self):
        order = self.take()
        self.refund(order, expect=400)  # nothing paid
        self.pay(order, ("cash", "200000"))
        self.refund(order, amount="200000.01", expect=400)
        self.refund(order, reason="other", amount="1", expect=400)  # says nothing
        self.refund(order, amount="1", items=[{"item_id": order.items.get().id, "quantity": 1}], expect=400)
        for role in ("waiter", "kitchen"):
            self.refund(order, client=self.client_for(self.staff(role)), expect=403)
            self.refund(order, client=self.client_for(self.staff(role)), preview=True, expect=403)
        self.refund(order, client=self.client_for(self.customer), expect=403)
        self.assertEqual(OrderRefund.objects.count(), 0)

    def test_payment_recorded_by_mistake(self):
        order = self.take(paid=True)
        self.refund(order, reason="entry_mistake", amount="10", expect=400)
        self.refund(order, reason="entry_mistake")
        self.assertEqual((order.payment_status, order.paid_amount, order.refunded_amount), (PaymentStatus.PENDING, 0, 0))
        self.pay(order, ("card", "200000"))
        self.assertEqual((order.payment_status, order.payment_method, order.paid_amount), (PaymentStatus.PAID, "card", D("200000")))
        self.refund(order, amount="1")
        self.refund(order, reason="entry_mistake", expect=400)
        self.assertEqual(order.refunded_amount, D("1"))

    def test_part_cash_part_card_goes_back_newest_first(self):
        order = self.take()
        self.pay(order, ("cash", "50000"))
        self.pay(order, ("card", "150000"))
        body = self.refund(order, amount="170000")
        self.assertEqual(body["refunds"][0]["parts"], [{"method": "card", "amount": "150000.00", "moved": False}, {"method": "cash", "amount": "20000.00", "moved": False}])
        body = self.refund(order, method="card")
        self.assertEqual(body["refunds"][1]["parts"], [{"method": "card", "amount": "30000.00", "moved": False}])


class WalletRefundTests(Base):
    """Refunds before the order is done, while the money is held, after it was
    released, and for cash. The ledger must balance after each."""

    def setUp(self):
        super().setUp()
        fund(self.customer, "500000")

    def pending(self):
        return bal(self.tenant, AccountKind.BUSINESS_PENDING)

    def revenue(self):
        return WalletAccount.objects.get(kind=AccountKind.SYSTEM_REVENUE, currency="IRT").balance

    def test_before_done(self):
        order = Order.objects.get(pk=self.order().pk)
        body = self.refund(order, amount="50000", method="cash")  # wallet money only goes back to the wallet
        self.assertEqual(body["refunds"][0]["parts"], [{"method": "wallet", "amount": "50000.00", "moved": True}])
        self.assertEqual((self.purse(), self.pending()), (D("350000"), D("150000")))
        row = self.finish(order)
        self.assertEqual((row.gross, row.commission), (D("150000"), D("15000")))
        self.assertHealthy()

    def test_held(self):
        order = Order.objects.get(pk=self.order().pk)
        row = self.finish(order)
        self.refund(order, amount="50000")
        row.refresh_from_db()
        self.assertEqual((row.refunded, row.commission_refunded, row.net), (D("50000"), D("5000"), D("135000")))
        self.assertEqual((self.purse(), self.pending(), self.revenue()), (D("350000"), D("135000"), D("15000")))
        settlement.release_due(now=timezone.now() + timedelta(days=4))
        self.assertEqual((self.pending(), bal(self.tenant)), (0, D("135000")))
        # And the rest after the money was released.
        self.refund(order)
        self.assertEqual((self.purse(), bal(self.tenant), self.revenue()), (D("500000"), 0, 0))
        self.assertEqual(order.payment_status, PaymentStatus.REFUNDED)
        self.assertHealthy()

    def test_whole_refund_while_held(self):
        order = Order.objects.get(pk=self.order().pk)
        self.finish(order)
        self.refund(order)
        self.assertEqual((self.purse(), self.pending(), self.revenue()), (D("500000"), 0, 0))
        settlement.release_due(now=timezone.now() + timedelta(days=4))
        self.assertEqual(bal(self.tenant), 0)
        self.assertHealthy()

    def test_cash_order_gives_commission_back_only(self):
        order = Order.objects.get(pk=self.order(PaymentMethod.CASH).pk)
        self.finish(order)
        self.assertEqual(bal(self.tenant), D("-20000"))
        self.pay(order, ("cash", "200000"))
        self.refund(order, amount="100000")
        self.assertEqual((bal(self.tenant), self.purse()), (D("-10000"), D("500000")))
        self.refund(order)
        self.assertEqual((bal(self.tenant), self.revenue()), (0, 0))
        self.assertHealthy()

    def test_many_small_refunds_leave_no_remainder(self):
        MenuItem.objects.filter(pk=self.item.pk).update(price=D("100003"))
        order = Order.objects.get(pk=self.order().pk)
        self.finish(order)
        for amount in ("33333", "33333", "33337"):
            self.refund(order, amount=amount)
        self.assertEqual((self.purse(), self.pending(), self.revenue()), (D("500000"), 0, 0))
        if connection.vendor != "sqlite":  # SQLite adds decimals up as floats
            self.assertHealthy()

    def test_points_follow_the_money(self):
        LoyaltyProgram.objects.create(tenant=self.tenant, enabled=True, spend_per_point={"IRT": "10000"})
        order = Order.objects.get(pk=self.order().pk)
        self.finish(order)
        points = lambda: LoyaltyAccount.objects.get(tenant=self.tenant, user=self.customer).points  # noqa: E731
        self.assertEqual(points(), 20)
        self.refund(order, amount="50000")
        self.assertEqual(points(), 15)
        self.refund(order)
        self.assertEqual(points(), 0)


class CancelTests(Base):
    def test_wallet_money_goes_back_even_from_ready(self):
        fund(self.customer, "500000")
        order = self.order()
        for status in (OrderStatus.CONFIRMED, OrderStatus.PREPARING, OrderStatus.READY):
            self.bll.update_order_status(user=self.owner, public_id=order.id, new_status=status)
        order = self.cancel(order)
        self.assertEqual((order.payment_status, order.refunded_amount, self.purse()), (PaymentStatus.REFUNDED, D("200000"), D("500000")))
        self.assertEqual(OrderRefund.objects.get().reason, "cancelled")
        self.assertHealthy()

    def test_cash_given_back_by_who_may_refund(self):
        order = self.cancel(self.take(paid=True))
        self.assertEqual((order.payment_status, order.refund_due_amount), (PaymentStatus.REFUNDED, 0))
        self.assertEqual(OrderRefund.objects.get().refunded_by, self.owner)

    def test_cash_kept_until_someone_may_refund(self):
        order = self.take(paid=True)
        with mock.patch("orders.services.payments.may_refund", return_value=False):
            order = self.cancel(order)
        self.assertEqual((order.payment_status, order.refund_due_amount), (PaymentStatus.PAID, D("200000")))
        self.refund(order, reason="entry_mistake", expect=400)
        self.refund(order, reason="cancelled")
        self.assertEqual((order.payment_status, order.refund_due_amount), (PaymentStatus.REFUNDED, 0))

    def test_partly_paid(self):
        order = self.take()
        self.pay(order, ("cash", "70000"))
        order = self.cancel(order)
        self.assertEqual((order.refunded_amount, order.payment_status), (D("70000"), PaymentStatus.REFUNDED))

    def test_unpaid(self):
        order = self.cancel(self.take())
        self.assertEqual((order.payment_status, OrderRefund.objects.count()), (PaymentStatus.PENDING, 0))

    def test_customer_cannot_cancel_a_ready_order(self):
        order = self.order(PaymentMethod.CASH)
        for status in (OrderStatus.CONFIRMED, OrderStatus.PREPARING, OrderStatus.READY):
            self.bll.update_order_status(user=self.owner, public_id=order.id, new_status=status)
        res = self.client_for(self.customer).post(f"/api/orders/{order.id}/cancel/", {}, format="json")
        self.assertGreaterEqual(res.status_code, 400)
        self.assertEqual(Order.objects.get(pk=order.pk).status, OrderStatus.READY)


class OnceTests(Base):
    def body(self, **kw):
        return {"branch_id": str(self.branch.id), "order_type": "pickup", "payment_method": "wallet",
                "items": [{"menu_item_id": str(self.item.id), "quantity": 1}], **kw}

    def test_customer_order_once(self):
        fund(self.customer, "1000000")
        me = self.client_for(self.customer)
        first = me.post("/api/orders/", self.body(idempotency_key="k1"), format="json")
        again = me.post("/api/orders/", self.body(idempotency_key="k1"), format="json")
        self.assertEqual((first.status_code, again.status_code, first.json()["id"]), (201, 201, again.json()["id"]))
        self.assertEqual((Order.objects.count(), self.purse()), (1, D("800000")))
        other = me.post("/api/orders/", self.body(idempotency_key="k1", payment_method="cash"), format="json")
        self.assertEqual((other.status_code, other.json()["error"]["code"]), (409, "idempotency_key_reused"))
        me.post("/api/orders/", self.body(), format="json")  # an old app sends no key
        self.assertEqual(Order.objects.count(), 2)

    def test_failed_request_can_be_repeated(self):
        me = self.client_for(self.customer)
        fund(self.customer, "1")
        self.assertGreaterEqual(me.post("/api/orders/", self.body(idempotency_key="k1"), format="json").status_code, 400)
        fund(self.customer, "500000")
        self.assertEqual(me.post("/api/orders/", self.body(idempotency_key="k1"), format="json").status_code, 201)

    def test_keys_are_per_person(self):
        for user in (self.owner, self.staff("cashier")):
            self.take(client=self.client_for(user), idempotency_key="same")
        self.assertEqual(Order.objects.count(), 2)

    def test_staff_actions_once(self):
        order = self.take(idempotency_key="t1")
        self.assertEqual(self.take(idempotency_key="t1").pk, order.pk)
        for _ in range(2):
            self.pay(order, ("cash", "50000"), key="payment-1")
        self.assertEqual(order.paid_amount, D("50000"))
        for _ in range(2):
            self.refund(order, amount="10000", key="refund-01")
        self.assertEqual(order.refunded_amount, D("10000"))
        table = self.take(order_type="dine_in", table_number=3)
        for _ in range(2):
            self.post(table, "items", {"items": [{"menu_item_id": str(self.tea.id), "quantity": 1}]}, key="more-0001")
        self.assertEqual(table.items.count(), 2)


class OptionRuleTests(Base):
    def setUp(self):
        super().setUp()
        self.size = self.group("Size", ["Small", "Large"], required=True)
        self.tops = self.group("Toppings", ["Milk", "Syrup", "Foam"], selection_type="multiple", max_selection=2)

    def group(self, name, options, **kw):
        group = ExtraGroup.objects.create(branch=self.branch, name=name, **kw)
        MenuItemExtraGroup.objects.create(item=self.item, extra_group=group)
        for i, option in enumerate(options):
            extra = Extra.objects.create(branch=self.branch, name=option, price=D(10 * (i + 1)), group=group)
            MenuItemExtra.objects.create(item=self.item, extra=extra)
        return group

    def order_with(self, *names):
        ids = [str(Extra.objects.get(name=n).id) for n in names]
        return self.boss.post(
            f"/api/orders/console-orders/tenants/{self.tenant.id}/branches/{self.branch.id}/take/",
            {"order_type": "pickup", "items": [{"menu_item_id": str(self.item.id), "quantity": 2, "extras": ids}]}, format="json",
        )

    def test_rules(self):
        for bad in ([], ["Milk"], ["Small", "Large"], ["Small", "Milk", "Syrup", "Foam"]):
            res = self.order_with(*bad)
            self.assertEqual((res.status_code, res.json()["error"]["code"]), (400, "extra_selection_invalid"), bad)
        self.assertEqual(self.order_with("Large").status_code, 201)

    def test_same_extra_twice_is_two_of_it(self):
        res = self.order_with("Small", "Syrup", "Syrup")
        self.assertEqual(res.status_code, 201, res.content)
        item = res.json()["items"][0]
        self.assertEqual({e["name"]: e["quantity"] for e in item["extras"]}, {"Small": 1, "Syrup": 2})
        self.assertEqual(item["total_price"], "400100.00")  # 2 × (200000 + 10 + 2×20)
        Extra.objects.filter(name="Syrup").update(name="Renamed")
        line = OrderItem.objects.get()
        self.assertEqual({e.shown_name for e in line.extras.all()}, {"Small", "Syrup ×2"})
        self.assertEqual(line.list_unit_price, D("200000"))

    def test_sold_out_or_switched_off_group_does_not_block(self):
        Extra.objects.filter(group=self.size).update(available=False)
        self.assertEqual(self.order_with().status_code, 201)
        Extra.objects.filter(group=self.size).update(available=True)
        ExtraGroup.objects.filter(pk=self.size.pk).update(is_active=False)
        self.assertEqual(self.order_with().status_code, 201)


class KitchenTests(Base):
    def test_dish_added_to_a_ready_order_goes_to_the_kitchen(self):
        order = self.take(order_type="dine_in", table_number=2)
        for status in (OrderStatus.PREPARING, OrderStatus.READY):
            self.bll.update_order_status(user=self.owner, public_id=order.id, new_status=status)
        self.assertFalse(order.items.filter(kitchen_ready_at=None).exists())
        self.post(order, "items", {"items": [{"menu_item_id": str(self.tea.id), "quantity": 1}]})
        self.assertEqual(order.status, OrderStatus.PREPARING)
        self.assertEqual([i.name for i in order.items.filter(kitchen_ready_at=None)], ["Tea"])


class StatisticsTests(Base):
    def test_revenue_less_refunds_and_real_money(self):
        paid = self.take(paid=True)
        self.refund(paid, amount="50000")
        wrong = self.take(paid=True)
        self.refund(wrong, reason="entry_mistake")
        served = self.take()
        Order.objects.filter(pk=served.pk).update(status=OrderStatus.PICKED_UP)
        self.cancel(self.take(paid=True))
        from analytics import services as analytics

        today = timezone.now()
        scope = analytics.Scope(self.tenant, [self.branch], today - timedelta(hours=1), today + timedelta(hours=1))
        money = analytics.money_received(scope)
        self.assertEqual((money["collected"], money["refunded"]), (400000, 250000))
        self.assertEqual((money["outstanding"], money["outstandingOrders"]), (200000, 1))


def refund_order_before_0018(order, *, actor=None):
    """``wallet.services.refund_order`` word for word as it was before partial
    refunds (commit fe9a99b): what runs when the code goes back a version and
    the database does not. Do not "fix" it."""
    payment = LedgerTransaction.objects.filter(order=order, kind=TransactionKind.ORDER_PAYMENT).first()
    if payment is None or hasattr(payment, "reversed_by"):
        return None
    legs = [wallet.Leg(entry.account, -entry.amount) for entry in payment.entries.select_related("account")]
    tx = wallet.post(
        kind=TransactionKind.ORDER_REFUND,
        currency=payment.currency,
        legs=legs,
        idempotency_key=f"order-refund:{order.id}",
        order=order,
        reverses=payment,
        description=f"Refund of order {order.order_number}",
        created_by=actor,
    )
    order.payment_status = PaymentStatus.REFUNDED
    order.save(update_fields=["payment_status", "updated_at"])
    return tx


class PreviousVersionTests(Base):
    """After going back a version, wallet money that partly went back must not
    go back a second time."""

    def setUp(self):
        super().setUp()
        fund(self.customer, "500000")

    def cancel_with_previous_version(self, order):
        order.refresh_from_db()
        Order.objects.filter(pk=order.pk).update(status=OrderStatus.CANCELLED)
        order.refresh_from_db()
        return refund_order_before_0018(order)

    def test_the_copy_does_refund_an_untouched_order(self):
        order = Order.objects.get(pk=self.order().pk)
        self.assertIsNotNone(self.cancel_with_previous_version(order))
        self.assertEqual(self.purse(), D("500000"))

    def test_no_second_refund_while_open(self):
        order = Order.objects.get(pk=self.order().pk)
        for amount, purse in (("50000", "350000"), ("30000", "380000")):
            self.refund(order, amount=amount)
            self.assertIsNone(refund_order_before_0018(order))
            self.assertEqual(self.purse(), D(purse))
        self.assertIsNone(self.cancel_with_previous_version(order))
        self.assertEqual(self.purse(), D("380000"))
        self.assertHealthy()
        # Forward again: the rest shows as owed, and goes back once.
        order.refresh_from_db()
        self.assertEqual(order.refund_due_amount, D("120000"))
        call_command("backfill_order_payments")
        self.assertEqual(self.purse(), D("380000"))
        self.refund(order)
        self.assertEqual((self.purse(), order.payment_status), (D("500000"), PaymentStatus.REFUNDED))
        self.refund(order, expect=400)
        self.assertEqual(self.purse(), D("500000"))
        self.assertHealthy()

    def test_no_second_refund_after_done_or_whole(self):
        order = Order.objects.get(pk=self.order().pk)
        self.finish(order)
        self.refund(order, amount="50000")
        self.assertIsNone(refund_order_before_0018(order))
        self.assertEqual(self.purse(), D("350000"))
        self.refund(order)
        self.assertIsNone(refund_order_before_0018(order))
        self.assertEqual(self.purse(), D("500000"))
        self.assertHealthy()

    def test_check_lists_open_partly_refunded_orders_and_writes_nothing(self):
        order = Order.objects.get(pk=self.order().pk)
        self.refund(order, amount="50000")
        out = StringIO()
        before = (LedgerTransaction.objects.count(), OrderRefund.objects.count(), self.purse())
        call_command("backfill_order_payments", "--check", stdout=out)
        self.assertIn("before going back a version): 1", out.getvalue())
        self.assertIn(order.order_number, out.getvalue())
        self.assertEqual((LedgerTransaction.objects.count(), OrderRefund.objects.count(), self.purse()), before)


class OldDayTests(Base):
    def test_refund_of_an_older_order_corrects_its_saved_day(self):
        from analytics import stats
        from analytics.models import BranchDayStats

        order = self.take(paid=True)
        Order.objects.filter(pk=order.pk).update(created_at=timezone.now() - timedelta(days=60), status="completed")
        stats.refresh_all(days_back=70)
        revenue = lambda: sum(r.revenue for r in BranchDayStats.objects.filter(branch=self.branch))  # noqa: E731
        self.assertEqual(revenue(), D("200000"))
        with self.captureOnCommitCallbacks(execute=True):
            self.refund(order, amount="50000")
        self.assertEqual(revenue(), D("150000"))


class BackfillTests(Base):
    """Orders from before payments were recorded."""

    def old(self, order, **fields):
        Order.objects.filter(pk=order.pk).update(paid_amount=0, refunded_amount=0, **fields)
        return Order.objects.get(pk=order.pk)

    def test_cash_estimated_refunded_and_cancelled(self):
        paid = self.old(self.take(), payment_status="paid", status="completed")
        refunded = self.old(self.take(), payment_status="refunded", status="cancelled")
        kept = self.old(self.take(), payment_status="paid", status="cancelled")
        self.take()  # unpaid: untouched
        self.assertEqual(payment_backfill.run()["recorded"], 3)
        self.assertEqual(payment_backfill.run()["recorded"], 0)
        for order in (paid, refunded, kept):
            order.refresh_from_db()
        self.assertTrue(OrderPayment.objects.get(order=paid).estimated)
        self.assertEqual((refunded.paid_amount, refunded.refunded_amount), (D("200000"), D("200000")))
        self.assertEqual((kept.payment_status, kept.refund_due_amount), ("paid", D("200000")))
        self.assertFalse(OrderRefund.objects.filter(order=kept).exists())
        call_command("backfill_order_payments", "--check")

    def test_old_wallet_order_is_exact_and_can_be_refunded(self):
        fund(self.customer, "500000")
        with mock.patch("orders.services.payments.record_wallet_payment"):
            order = self.order()
        order = Order.objects.get(pk=order.pk)
        self.assertEqual(order.paid_amount, 0)
        self.refund(order)  # records what is missing first
        payment = OrderPayment.objects.get(order=order)
        self.assertEqual((payment.estimated, payment.method), (False, "wallet"))
        self.assertEqual((order.payment_status, self.purse()), (PaymentStatus.REFUNDED, D("500000")))
        self.assertHealthy()


class SettlementUntouchedTests(Base):
    def test_charged_amounts_stay_as_they_were(self):
        fund(self.customer, "500000")
        order = Order.objects.get(pk=self.order().pk)
        before = self.finish(order)
        self.refund(order, amount="1000")
        after = OrderSettlement.objects.get(pk=before.pk)
        self.assertEqual((after.gross, after.commission), (before.gross, before.commission))
        self.assertEqual(after.net + after.refunded - after.commission_refunded, before.net)
        self.assertTrue(wallet.health()["ok"])


del Base, SettlementBase, TestCase
