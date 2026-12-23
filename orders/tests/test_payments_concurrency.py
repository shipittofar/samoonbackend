"""Two requests at the same moment, on a real database with row locks."""
import threading
import uuid
from decimal import Decimal
from unittest import skipUnless

from django.core.cache import cache
from django.db import connection, connections
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from menu.models import MenuCategory, MenuItem
from orders.models import Order, OrderPayment, OrderRefund, OrderStatus, PaymentStatus
from orders.services.orders_bll import OrdersBusinessLogicLayer
from orders.tests.test_console_websocket import make_branch, make_tenant_with_owner, make_user
from wallet import services as wallet
from wallet.models import WalletAccount
from wallet.tests.test_wallet import fund

D = Decimal


@skipUnless(connection.vendor == "postgresql", "needs real row locks")
class SameMomentTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, currency="IRT", ordering_enabled=True, wallet_payment_enabled=True,
                                  cash_payment_enabled=True)
        cat = MenuCategory.objects.create(branch=self.branch, name="Coffee")
        self.item = MenuItem.objects.create(branch=self.branch, category=cat, name="Espresso", price=D("200000"))
        self.customer = make_user()
        fund(self.customer, "2000000")

    def together(self, *calls):
        """Run the calls at once, each on its own connection; their answers."""
        gate, answers = threading.Barrier(len(calls)), [None] * len(calls)

        def run(i, call):
            try:
                gate.wait(10)
                answers[i] = call()
            except Exception as exc:  # noqa: BLE001 — reported by the assertions
                answers[i] = exc
            finally:
                connections.close_all()

        threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertFalse(any(t.is_alive() for t in threads), "stuck: deadlock?")
        return answers

    def poster(self, user, url, body):
        def call():
            client = APIClient()
            client.force_authenticate(user)
            return client.post(url, body, format="json").status_code

        return call

    def take(self, **body):
        client = APIClient()
        client.force_authenticate(self.owner)
        res = client.post(
            f"/api/orders/console-orders/tenants/{self.tenant.id}/branches/{self.branch.id}/take/",
            {"order_type": "pickup", "items": [{"menu_item_id": str(self.item.id), "quantity": 1}], **body}, format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        return Order.objects.get(pk=res.json()["id"])

    def tearDown(self):
        self.assertTrue(wallet.health()["ok"], wallet.health()["problems"])

    def test_same_order_sent_five_times(self):
        body = {"branch_id": str(self.branch.id), "order_type": "pickup", "payment_method": "wallet",
                "items": [{"menu_item_id": str(self.item.id), "quantity": 1}], "idempotency_key": "same-key"}
        codes = self.together(*[self.poster(self.customer, "/api/orders/", body)] * 5)
        self.assertEqual(codes, [201] * 5)
        self.assertEqual((Order.objects.count(), OrderPayment.objects.count()), (1, 1))
        self.assertEqual(WalletAccount.objects.get(user=self.customer, currency="IRT").balance, D("1800000"))

    def test_payments_never_exceed_the_order(self):
        order = self.take()
        url = f"/api/orders/console-orders/{order.id}/payments/"
        codes = self.together(*[
            self.poster(self.owner, url, {"payments": [{"method": "cash", "amount": "120000"}], "idempotency_key": uuid.uuid4().hex})
            for _ in range(4)
        ])
        self.assertEqual(sorted(codes), [200, 400, 400, 400])
        order.refresh_from_db()
        self.assertEqual(order.paid_amount, D("120000"))

    def test_same_payment_sent_twice(self):
        order = self.take()
        call = self.poster(self.owner, f"/api/orders/console-orders/{order.id}/payments/",
                           {"payments": [{"method": "cash", "amount": "50000"}], "idempotency_key": "one-payment"})
        self.assertEqual(self.together(call, call, call), [200] * 3)
        self.assertEqual(OrderPayment.objects.count(), 1)

    def test_refunds_never_exceed_the_payment(self):
        order = OrdersBusinessLogicLayer().create_order(customer=self.customer, validated_data={
            "branch_id": self.branch.id, "order_type": "pickup", "payment_method": "wallet",
            "items": [{"menu_item_id": self.item.id, "quantity": 1}]})
        url = f"/api/orders/console-orders/{order.id}/refunds/"
        codes = self.together(*[
            self.poster(self.owner, url, {"reason": "quality", "amount": "150000", "idempotency_key": uuid.uuid4().hex})
            for _ in range(4)
        ])
        self.assertEqual(sorted(codes), [200, 400, 400, 400])
        self.assertEqual(OrderRefund.objects.get().amount, D("150000"))

    def test_cancelling_while_paying(self):
        for _ in range(4):
            order = self.take()

            def cancel(order=order):
                OrdersBusinessLogicLayer().update_order_status(
                    user=self.owner, public_id=order.id, new_status=OrderStatus.CANCELLED)
                return 200

            pay = self.poster(self.owner, f"/api/orders/console-orders/{order.id}/payments/",
                              {"payments": [{"method": "cash", "amount": "200000"}], "idempotency_key": uuid.uuid4().hex})
            cancelled, paid = self.together(cancel, pay)
            order.refresh_from_db()
            self.assertEqual((cancelled, order.status), (200, OrderStatus.CANCELLED))
            # Paid first: given back. Cancelled first: the payment was refused.
            self.assertEqual(order.payment_status, PaymentStatus.REFUNDED if paid == 200 else PaymentStatus.PENDING)
            self.assertEqual(order.refund_due_amount, 0)
