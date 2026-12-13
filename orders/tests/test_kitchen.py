"""Kitchen display: the branch queue and the steps the kitchen may take."""
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership, make_tenant, make_user
from menu.models import Extra, MenuCategory, MenuItem, MenuItemExtra
from orders.models import Order, OrderStatus


class KitchenTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner, self.tenant = make_tenant()
        self.branch = make_branch(self.tenant)
        self.other_branch = make_branch(self.tenant)
        cat = MenuCategory.objects.create(branch=self.branch, name="Mains")
        self.kebab = MenuItem.objects.create(branch=self.branch, category=cat, name="Kebab", price=Decimal("100.00"))
        self.bread = Extra.objects.create(branch=self.branch, name="Extra bread", price=Decimal("5.00"))
        MenuItemExtra.objects.create(item=self.kebab, extra=self.bread)
        self.waiter = self.staff("waiter", self.branch)
        self.kitchen = self.staff("kitchen", self.branch)
        self.manager = self.staff("manager", self.branch)
        self.base = f"/api/orders/console-orders/tenants/{self.tenant.id}/branches/{self.branch.id}/"

    def staff(self, role, branch):
        user = make_user(first_name=role.title(), last_name="Rezaei")
        membership = make_membership(user=user, tenant=self.tenant)
        create_canonical_assignment(membership=membership, role=get_role(role), branch=branch)
        return user

    def take(self, table=4):
        self.client.force_authenticate(self.waiter)
        res = self.client.post(self.base + "take/", {
            "table_number": table, "guest_name": "Sara", "notes": "quick please",
            "items": [{"menu_item_id": str(self.kebab.id), "quantity": 2, "notes": "no onion",
                       "extras": [str(self.bread.id)]}],
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()["id"]

    def queue(self, user):
        self.client.force_authenticate(user)
        return self.client.get(self.base + "kitchen/")

    def move(self, user, order_id, status):
        self.client.force_authenticate(user)
        return self.client.patch(f"/api/orders/{order_id}/status/", {"status": status}, format="json")

    def test_a_waiter_order_shows_on_the_kitchen_screen(self):
        order_id = self.take()
        res = self.queue(self.kitchen)
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(body["branch_id"], str(self.branch.id))
        self.assertEqual(body["pending_count"], 0)
        [row] = body["orders"]
        self.assertEqual((row["id"], row["status"], row["table_number"]), (order_id, "accepted", 4))
        self.assertEqual((row["customer_name"], row["notes"]), ("Sara", "quick please"))
        self.assertIsNotNone(row["accepted_at"])
        self.assertIsNone(row["preparing_at"])
        [item] = row["items"]
        self.assertEqual((item["name"], item["quantity"], item["extras"]), ("Kebab", 2, ["Extra bread"]))

    def test_the_kitchen_starts_and_finishes_an_order_but_does_not_serve_it(self):
        order_id = self.take()
        self.assertEqual(self.move(self.kitchen, order_id, "preparing").status_code, 200)
        row = self.queue(self.kitchen).json()["orders"][0]
        self.assertEqual(row["status"], "preparing")
        self.assertIsNotNone(row["preparing_at"])
        self.assertEqual(self.move(self.kitchen, order_id, "ready").status_code, 200)
        self.assertIsNotNone(self.queue(self.kitchen).json()["orders"][0]["ready_since"])
        # Serving and cancelling stay with the floor staff.
        self.assertEqual(self.move(self.kitchen, order_id, "served").status_code, 403)
        self.assertEqual(self.move(self.waiter, order_id, "served").status_code, 200)
        self.assertEqual(self.queue(self.kitchen).json()["orders"], [])

    def test_the_kitchen_cannot_cancel(self):
        order_id = self.take()
        self.assertEqual(self.move(self.kitchen, order_id, "cancelled").status_code, 403)

    def test_who_sees_the_queue(self):
        self.take()
        self.assertEqual(self.queue(self.owner).status_code, 200)
        self.assertEqual(self.queue(self.manager).status_code, 200)
        self.assertEqual(self.queue(self.waiter).status_code, 200)  # orders.view
        elsewhere = self.staff("kitchen", self.other_branch)
        self.assertEqual(self.queue(elsewhere).status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.base + "kitchen/").status_code, 401)

    def test_managers_can_move_orders_on_the_kitchen_screen(self):
        order_id = self.take()
        self.assertEqual(self.move(self.manager, order_id, "preparing").status_code, 200)

    def test_pending_orders_are_counted_not_listed(self):
        order_id = self.take()
        Order.objects.filter(pk=order_id).update(status=OrderStatus.PENDING)
        body = self.queue(self.kitchen).json()
        self.assertEqual((body["pending_count"], body["orders"]), (1, []))
