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


class KitchenTimingTests(KitchenTests):
    """Dishes start so the whole order is ready together; same dishes are batched."""

    def setUp(self):
        super().setUp()
        cat = self.kebab.category
        self.kebab.preparation_time = 15
        self.kebab.save(update_fields=["preparation_time"])
        self.salad = MenuItem.objects.create(branch=self.branch, category=cat, name="Salad",
                                             price=Decimal("40.00"), preparation_time=5)
        self.soup = MenuItem.objects.create(branch=self.branch, category=cat, name="Soup", price=Decimal("30.00"))

    def order(self, *lines, table=4):
        self.client.force_authenticate(self.waiter)
        res = self.client.post(self.base + "take/", {
            "table_number": table,
            "items": [{"menu_item_id": str(item.id), "quantity": qty} for item, qty in lines],
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()["id"]

    def row(self, order_id, user=None):
        body = self.queue(user or self.kitchen).json()
        return next(r for r in body["orders"] if r["id"] == order_id), body

    def step(self, item_ids, step, user=None):
        self.client.force_authenticate(user or self.kitchen)
        return self.client.post(self.base + "kitchen/items/", {"item_ids": item_ids, "step": step}, format="json")

    @staticmethod
    def at(value):
        from django.utils.dateparse import parse_datetime
        return parse_datetime(value)

    def test_each_dish_starts_so_the_order_is_ready_together(self):
        order_id = self.order((self.kebab, 1), (self.salad, 1))
        row, body = self.row(order_id)
        kebab, salad = row["items"]
        self.assertEqual((kebab["prep_minutes"], salad["prep_minutes"]), (15, 5))
        target = self.at(row["target_at"])
        self.assertEqual((target - self.at(kebab["start_by"])).total_seconds(), 15 * 60)
        self.assertEqual((target - self.at(salad["start_by"])).total_seconds(), 5 * 60)
        # The slow dish starts now; the salad ten minutes later.
        self.assertLessEqual(self.at(kebab["start_by"]), self.at(body["server_time"]))
        self.assertEqual((self.at(salad["start_by"]) - self.at(kebab["start_by"])).total_seconds(), 600)

    def test_the_preparation_time_is_kept_from_when_it_was_ordered(self):
        order_id = self.order((self.kebab, 1))
        self.kebab.preparation_time = 40
        self.kebab.save(update_fields=["preparation_time"])
        [item] = self.row(order_id)[0]["items"]
        self.assertEqual((item["prep_minutes"], item["prep_known"]), (15, True))

    def test_a_dish_without_a_time_uses_the_branch_default(self):
        order_id = self.order((self.soup, 1))
        [item] = self.row(order_id)[0]["items"]
        self.assertEqual((item["prep_minutes"], item["prep_known"]), (10, False))

    def test_starting_and_finishing_dishes_moves_the_order(self):
        order_id = self.order((self.kebab, 1), (self.salad, 1))
        kebab, salad = self.row(order_id)[0]["items"]
        res = self.step([kebab["id"]], "start")
        self.assertEqual(res.status_code, 200, res.content)
        row = next(r for r in res.json()["orders"] if r["id"] == order_id)
        self.assertEqual(row["status"], "preparing")
        self.assertIsNotNone(row["items"][0]["started_at"])
        self.assertIsNone(row["items"][0]["start_by"])
        self.assertEqual(self.step([kebab["id"]], "ready").status_code, 200)
        self.assertEqual(self.row(order_id)[0]["status"], "preparing")
        self.assertEqual(self.step([salad["id"]], "ready").status_code, 200)
        row = self.row(order_id)[0]
        self.assertEqual(row["status"], "ready")
        self.assertTrue(all(i["done_at"] for i in row["items"]))

    def test_reset_undoes_a_dish(self):
        order_id = self.order((self.kebab, 1), (self.salad, 1))
        kebab = self.row(order_id)[0]["items"][0]
        self.step([kebab["id"]], "start")
        self.assertEqual(self.step([kebab["id"]], "reset").status_code, 200)
        self.assertIsNone(self.row(order_id)[0]["items"][0]["started_at"])

    def test_who_may_step_dishes(self):
        order_id = self.order((self.kebab, 1))
        [item] = self.row(order_id)[0]["items"]
        elsewhere = self.staff("kitchen", self.other_branch)
        self.assertEqual(self.step([item["id"]], "start", user=elsewhere).status_code, 403)
        self.assertEqual(self.step([item["id"]], "start", user=self.manager).status_code, 200)

    def test_dishes_of_another_branch_are_refused(self):
        other_cat = MenuCategory.objects.create(branch=self.other_branch, name="Mains")
        MenuItem.objects.create(branch=self.other_branch, category=other_cat, name="Kebab", price=Decimal("1"))
        from orders.models import OrderItem

        order_id = self.order((self.kebab, 1))
        item = OrderItem.objects.get(order_id=order_id)
        elsewhere = self.staff("kitchen", self.other_branch)
        self.client.force_authenticate(elsewhere)
        base = f"/api/orders/console-orders/tenants/{self.tenant.id}/branches/{self.other_branch.id}/"
        res = self.client.post(base + "kitchen/items/", {"item_ids": [item.id], "step": "start"}, format="json")
        self.assertEqual(res.status_code, 400)

    def test_the_same_dish_in_two_orders_is_one_batch(self):
        first = self.order((self.kebab, 2), table=4)
        second = self.order((self.kebab, 1), (self.salad, 1), table=7)
        body = self.queue(self.kitchen).json()
        [batch] = body["batches"]
        self.assertEqual((batch["name"], batch["total_quantity"], batch["started_quantity"]), ("Kebab", 3, 0))
        self.assertEqual({line["order_id"] for line in batch["lines"]}, {first, second})
        keys = {i["batch"] for r in body["orders"] for i in r["items"] if i["name"] == "Kebab"}
        self.assertEqual(keys, {batch["key"]})

    def test_a_new_dish_joins_one_started_moments_ago(self):
        from datetime import timedelta

        from django.utils import timezone

        from orders.models import OrderItem

        first = self.order((self.kebab, 2))
        OrderItem.objects.filter(order_id=first).update(kitchen_started_at=timezone.now() - timedelta(minutes=1))
        self.order((self.kebab, 1), table=7)
        [batch] = self.queue(self.kitchen).json()["batches"]
        self.assertEqual((batch["total_quantity"], batch["started_quantity"]), (3, 2))

    def test_a_dish_started_long_ago_is_not_joined(self):
        from datetime import timedelta

        from django.utils import timezone

        from orders.models import OrderItem

        first = self.order((self.kebab, 2))
        OrderItem.objects.filter(order_id=first).update(kitchen_started_at=timezone.now() - timedelta(minutes=5))
        self.order((self.kebab, 1), table=7)
        self.assertEqual(self.queue(self.kitchen).json()["batches"], [])

    def settings_call(self, user, data=None):
        self.client.force_authenticate(user)
        if data is None:
            return self.client.get(self.base + "kitchen/settings/")
        return self.client.patch(self.base + "kitchen/settings/", data, format="json")

    def test_settings_turn_the_features_off(self):
        self.assertEqual(self.settings_call(self.waiter).status_code, 200)
        self.assertEqual(self.settings_call(self.waiter, {"timing_enabled": False}).status_code, 403)
        res = self.settings_call(self.kitchen, {"timing_enabled": False, "batch_alerts_enabled": False,
                                                "batch_window_minutes": 3})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json(), {"timing_enabled": False, "batch_alerts_enabled": False,
                                      "batch_window_minutes": 3, "default_prep_minutes": 10})
        self.order((self.kebab, 1))
        self.order((self.kebab, 1), table=7)
        body = self.queue(self.kitchen).json()
        self.assertEqual(body["batches"], [])
        self.assertEqual(body["settings"]["timing_enabled"], False)
        self.assertTrue(all(r["target_at"] is None for r in body["orders"]))
        self.assertTrue(all(i["start_by"] is None for r in body["orders"] for i in r["items"]))

    def test_settings_are_checked(self):
        res = self.settings_call(self.kitchen, {"batch_window_minutes": 0})
        self.assertEqual(res.status_code, 400)
