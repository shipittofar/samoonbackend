"""Console analytics worked out from real orders and reservations."""
import uuid
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership, make_tenant, make_user
from menu.models import MenuCategory, MenuItem
from orders.models import Order, OrderItem, OrderStatus
from reservations.models import Reservation
from reservations.models.reservation import ReservationStatus

BASE = "/api/admin/analytics/"


class AnalyticsTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner, self.tenant = make_tenant()
        self.branch = make_branch(self.tenant, currency="IRT", time_zone="Asia/Tehran")
        self.other = make_branch(self.tenant)
        mains = MenuCategory.objects.create(branch=self.branch, name="Mains")
        drinks = MenuCategory.objects.create(branch=self.branch, name="Drinks")
        self.kebab = MenuItem.objects.create(branch=self.branch, category=mains, name="Kebab", price=Decimal("100"))
        self.tea = MenuItem.objects.create(branch=self.branch, category=drinks, name="Tea", price=Decimal("20"))
        self.soup = MenuItem.objects.create(branch=self.branch, category=mains, name="Soup", price=Decimal("30"))
        other_cat = MenuCategory.objects.create(branch=self.other, name="Mains")
        self.pizza = MenuItem.objects.create(branch=self.other, category=other_cat, name="Pizza", price=Decimal("90"))
        self.now = timezone.now()
        self.customer = make_user()
        # This period (last 30 days)
        self.order(self.branch, days_ago=1, items=[(self.kebab, 2), (self.tea, 1)], customer=self.customer)  # 220
        self.order(self.branch, days_ago=3, items=[(self.tea, 4)])  # 80
        self.order(self.other, days_ago=2, items=[(self.pizza, 1)])  # 90
        self.order(self.branch, days_ago=2, items=[(self.kebab, 5)], status=OrderStatus.CANCELLED)  # not counted
        # The 30 days before
        self.order(self.branch, days_ago=40, items=[(self.kebab, 1)], customer=self.customer)  # 100
        # Reservations
        self.reserve(days_ago=5, status=ReservationStatus.COMPLETED)
        self.reserve(days_ago=4, status=ReservationStatus.CANCELLED)
        self.reserve(days_ago=-2, status=ReservationStatus.CONFIRMED)  # upcoming

    def order(self, branch, *, days_ago, items, status=OrderStatus.COMPLETED, customer=None):
        o = Order.objects.create(order_number=f"ORD-{uuid.uuid4().hex[:8]}", branch=branch, order_type="pickup",
                                 status=status, customer=customer)
        total = Decimal("0")
        for item, qty in items:
            OrderItem.objects.create(order=o, menu_item=item, name=item.name, quantity=qty,
                                     unit_price=item.price, total_price=item.price * qty)
            total += item.price * qty
        Order.objects.filter(pk=o.pk).update(subtotal=total, total=total, created_at=self.now - timedelta(days=days_ago))
        return o

    def reserve(self, *, days_ago, status):
        return Reservation.objects.create(branch=self.branch, guest_name="G", guest_phone="0912", party_size=2,
                                          reserved_at=self.now - timedelta(days=days_ago), status=status)

    def get(self, path, user=None, **params):
        self.client.force_authenticate(user or self.owner)
        return self.client.get(BASE + path, {"tenantId": str(self.tenant.id), **params})

    def test_summary_for_the_whole_business(self):
        res = self.get("summary/")
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(body["currency"], "IRT")
        self.assertEqual((body["totalRevenue"], body["totalOrders"]), (390.0, 3))
        self.assertEqual(body["revenueChangePct"], 290.0)  # 390 vs 100
        self.assertEqual(body["ordersChangePct"], 200.0)
        self.assertEqual(body["totalReservations"], 1)  # completed one; cancelled left out, upcoming is after the period
        self.assertEqual(body["newCustomers"], 0)  # first ordered 40 days ago
        self.assertEqual((body["activeVendors"], body["activePromotions"]), (0, 0))

    def test_revenue_with_daily_series_and_top_items(self):
        body = self.get("revenue/", branchId=str(self.branch.id)).json()
        self.assertEqual((body["totalRevenue"], body["totalOrders"], body["averageOrderValue"]), (300.0, 2, 150.0))
        self.assertEqual(len(body["dailyRevenue"]), 31)
        self.assertEqual(sum(d["value"] for d in body["dailyRevenue"]), 300.0)
        self.assertEqual([(i["name"], i["orderCount"], i["revenue"]) for i in body["topItems"]],
                         [("Kebab", 2, 200.0), ("Tea", 5, 100.0)])
        self.assertEqual(body["topItems"][0]["trendPct"], 100.0)  # 200 vs 100

    def test_reservations(self):
        body = self.get("reservations/").json()
        self.assertEqual((body["totalReservations"], body["upcomingReservations"], body["cancelledReservations"],
                          body["completedReservations"]), (2, 1, 1, 1))
        self.assertEqual(len(body["dailyReservations"]), 31)

    def test_menu_performance(self):
        body = self.get("menu/", branchId=str(self.branch.id)).json()
        self.assertEqual([i["name"] for i in body["topSellers"]], ["Tea", "Kebab"])
        self.assertEqual(body["slowMovers"][0]["name"], "Soup")  # never sold
        self.assertEqual(body["slowMovers"][0]["orderCount"], 0)
        cats = {c["category"]: c for c in body["categoryPerformance"]}
        self.assertEqual((cats["Mains"]["itemCount"], cats["Mains"]["orderCount"], cats["Mains"]["revenue"]), (2, 2, 200.0))
        self.assertEqual((body["totalItemsSold"], body["totalMenuRevenue"]), (7, 300.0))

    def test_branch_page(self):
        self.client.force_authenticate(self.owner)
        body = self.client.get(f"{BASE}branches/{self.branch.id}/", {"tenantId": str(self.tenant.id)}).json()
        self.assertEqual(body["revenue"]["totalRevenue"], 300.0)
        self.assertEqual(body["orders"]["ordersByStatus"], {"completed": 2, "cancelled": 1})
        self.assertEqual(body["reservations"]["upcomingReservations"], 1)

    def test_custom_period(self):
        body = self.get("summary/", dateFrom=(self.now - timedelta(days=60)).date().isoformat(),
                        dateTo=(self.now - timedelta(days=31)).date().isoformat()).json()
        self.assertEqual((body["totalRevenue"], body["totalOrders"]), (100.0, 1))
        self.assertEqual(self.get("summary/", dateFrom="nope").status_code, 400)

    def test_who_may_see_it(self):
        def staff(role, branch):
            user = make_user()
            create_canonical_assignment(membership=make_membership(user=user, tenant=self.tenant), role=get_role(role), branch=branch)
            return user

        marketer = staff("marketing", self.branch)
        # Only the branches they may see analytics for.
        self.assertEqual(self.get("summary/", marketer).json()["totalRevenue"], 300.0)
        self.assertEqual(self.get("summary/", marketer, branchId=str(self.other.id)).status_code, 403)
        self.assertEqual(self.get("summary/", staff("kitchen", self.branch)).status_code, 403)
        self.assertEqual(self.get("summary/", make_user()).status_code, 403)
        self.client.logout()
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(BASE + "summary/", {"tenantId": str(self.tenant.id)}).status_code, 401)
        self.assertEqual(self.get("summary/", tenantId=str(uuid.uuid4())).status_code, 404)
        self.assertEqual(self.get("summary/", tenantId="not-a-uuid").status_code, 404)
