"""Live operations board: open orders, today's reservations and counts for one branch."""
from datetime import timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership, make_tenant, make_user
from menu.models import MenuCategory, MenuItem
from orders.models import Order, OrderStatus, OrderStatusHistory
from reservations.models import Reservation, ReservationStatus
from reservations.models.waitlist import WaitlistEntry, WaitlistSource


class LiveBoardTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner, self.tenant = make_tenant()
        self.branch = make_branch(self.tenant, time_zone="Asia/Tehran")
        self.other_branch = make_branch(self.tenant)
        cat = MenuCategory.objects.create(branch=self.branch, name="Mains")
        self.kebab = MenuItem.objects.create(branch=self.branch, category=cat, name="Kebab", price=Decimal("100.00"))
        self.waiter = self.staff("waiter", self.branch)
        self.kitchen = self.staff("kitchen", self.branch)
        self.base = f"/api/orders/console-orders/tenants/{self.tenant.id}/branches/{self.branch.id}/"

    def staff(self, role, branch):
        user = make_user(first_name=role.title(), last_name="Rezaei")
        membership = make_membership(user=user, tenant=self.tenant)
        create_canonical_assignment(membership=membership, role=get_role(role), branch=branch)
        return user

    def take(self, table=4, quantity=2):
        self.client.force_authenticate(self.waiter)
        res = self.client.post(self.base + "take/", {
            "table_number": table, "guest_name": "Sara",
            "items": [{"menu_item_id": str(self.kebab.id), "quantity": quantity}],
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()["id"]

    def move(self, order_id, status):
        self.client.force_authenticate(self.waiter)
        res = self.client.patch(f"/api/orders/{order_id}/status/", {"status": status}, format="json")
        self.assertEqual(res.status_code, 200, res.content)

    def board(self, user=None):
        self.client.force_authenticate(user or self.owner)
        return self.client.get(self.base + "live/")

    def reserve(self, minutes_from_now, status=ReservationStatus.CONFIRMED, party=4, branch=None):
        return Reservation.objects.create(
            branch=branch or self.branch, guest_name="Ali", guest_phone="09120000000", party_size=party,
            reserved_at=timezone.now() + timedelta(minutes=minutes_from_now), status=status,
        )

    def test_open_orders_show_with_their_state(self):
        served = self.take(table=1)
        self.move(served, "preparing")
        self.move(served, "ready")
        self.move(served, "served")
        cooking = self.take(table=2, quantity=3)
        self.move(cooking, "preparing")

        res = self.board()
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(body["time_zone"], "Asia/Tehran")
        [row] = body["orders"]
        self.assertEqual((row["id"], row["status"], row["table_number"]), (cooking, "preparing", 2))
        self.assertEqual((row["customer_name"], row["item_count"]), ("Sara", 3))
        self.assertEqual(row["items"], [{"name": "Kebab", "quantity": 3}])
        self.assertFalse(row["late"])
        self.assertNotIn("total", row)
        stats = body["stats"]
        self.assertEqual((stats["open_orders"], stats["orders_today"], stats["completed_today"]), (1, 2, 1))
        self.assertIsNotNone(stats["avg_prep_minutes"])

    def test_late_orders_are_flagged(self):
        order_id = self.take()
        long_ago = timezone.now() - timedelta(minutes=45)
        Order.objects.filter(pk=order_id).update(created_at=long_ago)
        OrderStatusHistory.objects.filter(order_id=order_id).update(timestamp=long_ago)
        self.branch.order_warn_minutes = 10
        self.branch.save(update_fields=["order_warn_minutes"])
        pending = Order.objects.create(branch=self.branch, order_type="dine_in", status=OrderStatus.PENDING)
        Order.objects.filter(pk=pending.pk).update(created_at=timezone.now() - timedelta(minutes=12))

        body = self.board().json()
        rows = {r["id"]: r for r in body["orders"]}
        self.assertTrue(rows[order_id]["late"])
        self.assertTrue(rows[str(pending.pk)]["late"])
        self.assertIsNone(rows[str(pending.pk)]["accepted_at"])
        self.assertEqual((body["stats"]["late_orders"], body["stats"]["pending_orders"]), (2, 1))

    def test_todays_reservations_and_waitlist(self):
        soon = self.reserve(20)
        late = self.reserve(-30, party=2)
        seated = self.reserve(-60, status=ReservationStatus.SEATED)
        self.reserve(-90, status=ReservationStatus.NO_SHOW)
        self.reserve(10, status=ReservationStatus.CANCELLED)
        self.reserve(10, branch=self.other_branch)
        WaitlistEntry.objects.create(
            branch=self.branch, source=WaitlistSource.WALK_IN,
            day=timezone.now().astimezone(ZoneInfo("Asia/Tehran")).date(), party_size=3,
        )

        body = self.board().json()
        rows = {r["id"]: r for r in body["reservations"]}
        self.assertEqual(set(rows), {str(soon.id), str(late.id), str(seated.id)})
        self.assertTrue(rows[str(soon.id)]["arriving_soon"])
        self.assertTrue(rows[str(late.id)]["late"])
        self.assertFalse(rows[str(seated.id)]["late"])
        stats = body["stats"]
        self.assertEqual(stats["seated_now"], 1)
        self.assertEqual(stats["guests_expected"], 6)
        self.assertEqual(stats["no_shows_today"], 1)
        self.assertEqual(stats["late_reservations"], 1)

    def test_who_may_open_the_board(self):
        self.assertEqual(self.board(self.waiter).status_code, 200)
        self.assertEqual(self.board(self.kitchen).status_code, 200)
        elsewhere = self.staff("waiter", self.other_branch)
        self.assertEqual(self.board(elsewhere).status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.base + "live/").status_code, 401)

    def test_old_orders_stay_off_the_board(self):
        order_id = self.take()
        Order.objects.filter(pk=order_id).update(created_at=timezone.now() - timedelta(hours=30))
        self.assertEqual(self.board().json()["orders"], [])
