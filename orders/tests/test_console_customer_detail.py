"""One customer in the console: profile, reviews, and the ``customer`` filter
on the console order and reservation lists."""
import uuid
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from orders.models import OrderStatus
from orders.tests.test_console_tenant_customers import (
    make_branch,
    make_order,
    make_reservation,
    make_tenant_with_owner,
    make_user,
)
from reviews.models import Review

BASE = "/api/orders/console-orders/tenants/{t}/"


class ConsoleCustomerDetailTests(TestCase):
    def setUp(self):
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch_a = make_branch(self.tenant, name="A")
        self.branch_b = make_branch(self.tenant, name="B")
        self.customer = make_user(first_name="Ada", last_name="L")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.base = BASE.format(t=self.tenant.id)

    def detail(self, customer=None):
        return self.client.get(f"{self.base}customers/{(customer or self.customer).id}/")

    def test_profile_counts_and_money(self):
        make_order(self.branch_a, customer=self.customer, total=Decimal("10.00"))
        make_order(self.branch_a, customer=self.customer, total=Decimal("20.00"))
        make_order(self.branch_b, customer=self.customer, total=Decimal("99.00"), status=OrderStatus.CANCELLED)
        make_reservation(self.branch_b, customer=self.customer)

        res = self.detail()

        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["id"], str(self.customer.id))
        self.assertEqual(res.data["first_name"], "Ada")
        self.assertEqual(res.data["orders_count"], 3)
        self.assertEqual(res.data["reservations_count"], 1)
        self.assertEqual(Decimal(res.data["total_spent"]), Decimal("30"))  # the cancelled order is left out
        self.assertEqual(Decimal(res.data["avg_order_value"]), Decimal("15"))
        self.assertIsNotNone(res.data["first_activity_at"])
        self.assertEqual(res.data["currency"], "IRT")
        rows = {b["branch_name"]: (b["orders_count"], b["reservations_count"]) for b in res.data["branches"]}
        self.assertEqual(rows, {"A": (2, 0), "B": (1, 1)})

    def test_reservation_only_customer(self):
        make_reservation(self.branch_a, customer=self.customer)
        res = self.detail()
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(Decimal(res.data["total_spent"]), 0)
        self.assertIsNone(res.data["last_order_at"])
        self.assertIsNone(res.data["favorite_item"])

    def test_other_business_activity_stays_out(self):
        _, other = make_tenant_with_owner()
        make_order(make_branch(other), customer=self.customer, total=Decimal("500"))
        self.assertEqual(self.detail().status_code, 404)  # not a customer here yet

        make_order(self.branch_a, customer=self.customer, total=Decimal("7"))
        res = self.detail()
        self.assertEqual(res.data["orders_count"], 1)
        self.assertEqual(Decimal(res.data["total_spent"]), Decimal("7"))

    def test_only_the_owner(self):
        make_order(self.branch_a, customer=self.customer)
        self.client.force_authenticate(make_user())
        self.assertEqual(self.detail().status_code, 403)
        self.assertEqual(self.client.get(f"{self.base}customers/{self.customer.id}/reviews/").status_code, 403)

    def test_orders_filter(self):
        mine = make_order(self.branch_a, customer=self.customer)
        make_order(self.branch_a, customer=make_user())
        res = self.client.get(f"{self.base}branches/", {"customer": str(self.customer.id)})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual([o["order_number"] for o in res.data["results"]], [mine.order_number])
        self.assertEqual(self.client.get(f"{self.base}branches/", {"customer": "x"}).status_code, 404)

    def test_reservations_filter(self):
        mine = make_reservation(self.branch_a, customer=self.customer)
        make_reservation(self.branch_a, customer=make_user())
        url = f"/api/reservations/console-reservations/tenants/{self.tenant.id}/"
        res = self.client.get(url, {"customer": str(self.customer.id)})
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual([r["id"] for r in res.data["results"]], [str(mine.id)])
        self.assertEqual(self.client.get(url, {"customer": "x"}).status_code, 400)

    def test_reviews_of_this_business_only(self):
        _, other = make_tenant_with_owner()
        Review.objects.create(tenant=self.tenant, customer=self.customer, rating=4, comment="Good")
        Review.objects.create(tenant=self.tenant, customer=make_user(), rating=1)
        Review.objects.create(tenant=other, customer=self.customer, rating=2)
        res = self.client.get(f"{self.base}customers/{self.customer.id}/reviews/")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual([(r["rating"], r["comment"]) for r in res.data], [(4, "Good")])

    def test_unknown_customer(self):
        res = self.client.get(f"{self.base}customers/{uuid.uuid4()}/")
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.data["error"]["code"], "user_not_found")
