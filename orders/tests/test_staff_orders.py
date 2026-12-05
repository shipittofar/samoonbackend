"""Orders a waiter or cashier takes in the console from the branch's menu."""
import uuid
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership, make_tenant, make_user
from menu.models import Extra, MenuCategory, MenuItem, MenuItemExtra
from orders.models import Order, OrderStatus, PaymentMethod, PaymentStatus


class StaffOrderTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner, self.tenant = make_tenant()
        self.tenant.tax_percentage = Decimal("10")
        self.tenant.service_charge_percentage = Decimal("5")
        self.tenant.save()
        # Online ordering is off: staff can still take orders in person.
        self.branch = make_branch(self.tenant, ordering_enabled=False, table_ordering_enabled=False)
        self.other_branch = make_branch(self.tenant)
        cat = MenuCategory.objects.create(branch=self.branch, name="Mains")
        self.kebab = MenuItem.objects.create(branch=self.branch, category=cat, name="Kebab", price=Decimal("100.00"))
        self.tea = MenuItem.objects.create(branch=self.branch, category=cat, name="Tea", price=Decimal("20.00"))
        self.extra = Extra.objects.create(branch=self.branch, name="Extra bread", price=Decimal("5.00"))
        MenuItemExtra.objects.create(item=self.kebab, extra=self.extra)
        other_cat = MenuCategory.objects.create(branch=self.other_branch, name="Mains")
        self.elsewhere = MenuItem.objects.create(branch=self.other_branch, category=other_cat, name="Pizza", price=Decimal("90.00"))
        self.waiter = self.staff("waiter", self.branch)
        self.kitchen = self.staff("kitchen", self.branch)
        self.base = f"/api/orders/console-orders/tenants/{self.tenant.id}/branches/{self.branch.id}/"

    def staff(self, role, branch):
        user = make_user(first_name="Ali", last_name="Rezaei")
        membership = make_membership(user=user, tenant=self.tenant)
        create_canonical_assignment(membership=membership, role=get_role(role), branch=branch)
        return user

    def take(self, user, body, expected=None):
        self.client.force_authenticate(user)
        res = self.client.post(self.base + "take/", body, format="json")
        if expected is not None:
            self.assertEqual(res.status_code, expected, res.content)
        return res

    def items(self, *pairs, extras=None):
        return [{"menu_item_id": str(i.id), "quantity": q, **({"extras": [str(e.id) for e in extras]} if extras and i == self.kebab else {})}
                for i, q in pairs]

    def test_waiter_takes_a_table_order_that_goes_straight_to_the_kitchen(self):
        res = self.take(self.waiter, {
            "table_number": 4, "guest_name": "Table 4 — Sara", "notes": "no onion",
            "items": self.items((self.kebab, 2), (self.tea, 1), extras=[self.extra]),
        }, 201).json()
        self.assertEqual(res["status"], OrderStatus.CONFIRMED)
        self.assertEqual(res["table_number"], 4)
        self.assertEqual(res["guest_name"], "Table 4 — Sara")
        self.assertEqual(res["taken_by_name"], "Ali R.")
        self.assertEqual(res["payment_status"], PaymentStatus.PENDING)
        # 2×100 + 5 bread + 20 tea = 225; tax 10% = 22.50; dine-in service 5% = 11.25
        self.assertEqual((res["subtotal"], res["tax"], res["service_charge"], res["total"]), ("225.00", "22.50", "11.25", "258.75"))
        order = Order.objects.get(pk=res["id"])
        self.assertIsNone(order.customer)
        self.assertEqual(order.taken_by, self.waiter)
        # The console list shows who took it and for which table.
        self.client.force_authenticate(self.owner)
        listed = self.client.get(self.base).json()["results"][0]
        self.assertEqual((listed["table_number"], listed["taken_by_name"], listed["guest_name"]), (4, "Ali R.", "Table 4 — Sara"))

    def test_rules(self):
        self.take(self.waiter, {"items": self.items((self.kebab, 1))}, 400)  # dine-in needs a table
        self.take(self.waiter, {"order_type": "delivery", "items": self.items((self.kebab, 1))}, 400)
        self.take(self.waiter, {"table_number": 1, "payment_method": "wallet", "items": self.items((self.kebab, 1))}, 400)
        res = self.take(self.waiter, {"table_number": 1, "items": self.items((self.elsewhere, 1))}, 400)
        self.assertIn("this branch", str(res.content))
        self.take(self.waiter, {"table_number": 1, "items": []}, 400)
        pickup = self.take(self.waiter, {"order_type": "pickup", "table_number": 9, "items": self.items((self.tea, 1))}, 201).json()
        self.assertIsNone(pickup["table_number"])
        self.assertEqual(pickup["service_charge"], "0.00")

    def test_only_staff_who_may_take_orders_at_that_branch(self):
        self.assertEqual(self.take(self.kitchen, {"table_number": 1, "items": self.items((self.tea, 1))}).status_code, 403)
        waiter_elsewhere = self.staff("waiter", self.other_branch)
        self.assertEqual(self.take(waiter_elsewhere, {"table_number": 1, "items": self.items((self.tea, 1))}).status_code, 403)
        self.assertEqual(self.take(make_user(), {"table_number": 1, "items": self.items((self.tea, 1))}).status_code, 403)
        self.take(self.owner, {"table_number": 1, "items": self.items((self.tea, 1))}, 201)

    def test_customer_found_by_phone_gets_the_order_in_their_history(self):
        customer = make_user(phone_number="+989121234567", first_name="Mina", last_name="Karimi")
        self.client.force_authenticate(self.waiter)
        found = self.client.get(self.base + "find-customer/", {"phone": "0912 123 4567"}).json()["customer"]
        self.assertEqual(found, {"id": str(customer.id), "name": "Mina K."})
        self.assertIsNone(self.client.get(self.base + "find-customer/", {"phone": "09350000000"}).json()["customer"])
        self.assertEqual(self.client.get(self.base + "find-customer/", {"phone": "abc"}).status_code, 400)
        self.client.force_authenticate(self.kitchen)
        self.assertEqual(self.client.get(self.base + "find-customer/", {"phone": "09121234567"}).status_code, 403)
        res = self.take(self.waiter, {"table_number": 2, "customer_id": found["id"], "guest_name": "ignored",
                                      "items": self.items((self.tea, 1))}, 201).json()
        self.assertEqual(res["guest_name"], "")
        self.assertEqual(Order.objects.get(pk=res["id"]).customer, customer)

    def test_adding_to_an_open_table_order(self):
        order = self.take(self.waiter, {"table_number": 3, "items": self.items((self.kebab, 1))}, 201).json()
        url = f"/api/orders/console-orders/{order['id']}/items/"
        self.client.force_authenticate(self.waiter)
        more = self.client.post(url, {"items": self.items((self.tea, 2))}, format="json")
        self.assertEqual(more.status_code, 200, more.content)
        body = more.json()
        self.assertEqual(len(body["items"]), 2)
        self.assertEqual((body["subtotal"], body["total"]), ("140.00", "161.00"))  # +14 tax +7 service
        self.client.force_authenticate(self.kitchen)
        self.assertEqual(self.client.post(url, {"items": self.items((self.tea, 1))}, format="json").status_code, 403)
        # Once paid, a new order is needed.
        self.client.force_authenticate(self.waiter)
        self.assertEqual(self.client.post(f"/api/orders/console-orders/{order['id']}/paid/", {}, format="json").status_code, 200)
        self.assertEqual(self.client.post(url, {"items": self.items((self.tea, 1))}, format="json").status_code, 400)

    def test_marking_paid(self):
        order = self.take(self.waiter, {"table_number": 5, "items": self.items((self.tea, 1))}, 201).json()
        url = f"/api/orders/console-orders/{order['id']}/paid/"
        self.client.force_authenticate(self.kitchen)
        self.assertEqual(self.client.post(url, {}, format="json").status_code, 403)
        self.client.force_authenticate(self.waiter)
        paid = self.client.post(url, {"payment_method": "card"}, format="json").json()
        self.assertEqual((paid["payment_status"], paid["payment_method"]), (PaymentStatus.PAID, PaymentMethod.CARD))
        # Paid right away when taking it (cashier at the counter).
        cashier = self.staff("cashier", self.branch)
        quick = self.take(cashier, {"order_type": "pickup", "paid": True, "items": self.items((self.tea, 1))}, 201).json()
        self.assertEqual(quick["payment_status"], PaymentStatus.PAID)
        # Kitchen staff cannot take payment, so cannot mark paid on taking either.
        self.assertEqual(self.take(self.kitchen, {"order_type": "pickup", "paid": True, "items": self.items((self.tea, 1))}).status_code, 403)
        # An online wallet order is not "paid in person".
        online = Order.objects.create(order_number=f"ORD-{uuid.uuid4().hex[:8]}", branch=self.branch, order_type="pickup",
                                      payment_method=PaymentMethod.WALLET, status=OrderStatus.CONFIRMED)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(f"/api/orders/console-orders/{online.id}/paid/", {}, format="json").status_code, 400)

    def test_console_shows_one_order_to_branch_staff_only(self):
        order = self.take(self.waiter, {"table_number": 6, "guest_name": "Reza", "items": self.items((self.tea, 1))}, 201).json()
        url = f"/api/orders/console-orders/{order['id']}/"
        self.client.force_authenticate(self.kitchen)  # orders.view at this branch
        body = self.client.get(url).json()
        self.assertEqual((body["order_number"], body["guest_name"], body["taken_by_name"]), (order["order_number"], "Reza", "Ali R."))
        self.assertEqual([h["status"] for h in body["status_history"]], [OrderStatus.CONFIRMED])
        self.client.force_authenticate(self.staff("waiter", self.other_branch))
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(f"/api/orders/console-orders/{uuid.uuid4()}/").status_code, 404)
