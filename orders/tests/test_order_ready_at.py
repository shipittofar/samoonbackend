"""A pickup can be ordered ahead to be ready at a set time (the day route's arrival)."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from orders.models import Order, OrderType, PaymentMethod
from orders.tests.test_orders_runtime import make_branch, make_menu_item, make_tenant_with_owner, make_user


class OrderReadyAtTests(TestCase):
    def setUp(self):
        _, tenant = make_tenant_with_owner()
        self.branch = make_branch(tenant)
        self.item = make_menu_item(self.branch)
        self.client = APIClient()
        self.client.force_authenticate(user=make_user())

    def post(self, **extra):
        body = {
            "branch_id": str(self.branch.id),
            "order_type": OrderType.PICKUP,
            "payment_method": PaymentMethod.CASH,
            "items": [{"menu_item_id": str(self.item.id), "quantity": 1}],
            **extra,
        }
        return self.client.post("/api/orders/", body, format="json")

    def test_pickup_ready_at_is_saved_and_returned(self):
        when = timezone.now() + timedelta(minutes=40)
        res = self.post(ready_at=when.isoformat())
        self.assertEqual(res.status_code, 201, res.data)
        order = Order.objects.get(pk=res.data["id"])
        self.assertEqual(order.ready_at.replace(microsecond=0), when.replace(microsecond=0))
        self.assertIsNotNone(res.data["ready_at"])

    def test_without_ready_at_it_is_as_soon_as_possible(self):
        res = self.post()
        self.assertEqual(res.status_code, 201, res.data)
        self.assertIsNone(res.data["ready_at"])

    def test_refused_when_past_too_far_or_not_pickup(self):
        now = timezone.now()
        for extra in (
            {"ready_at": (now - timedelta(hours=1)).isoformat()},
            {"ready_at": (now + timedelta(hours=13)).isoformat()},
            {"ready_at": (now + timedelta(minutes=30)).isoformat(), "order_type": OrderType.DINE_IN, "table_number": 3},
        ):
            res = self.post(**extra)
            self.assertEqual(res.status_code, 400, extra)
            self.assertIn("ready_at", str(res.data))
        self.assertFalse(Order.objects.exists())
