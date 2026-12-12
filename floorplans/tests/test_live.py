"""Phase 5: the staff's live floor view. Each table's state now (free,
reserved, due, seated), the reservations behind it and its open orders, and
walk-in guests seated by staff."""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from floorplans.services.live import live_floor
from floorplans.tests.test_floorplans import api, layout, table
from orders.models import Order, OrderStatus, OrderType, PaymentMethod
from orders.tests.test_console_websocket import assign_role, make_branch, make_tenant_with_owner, make_user
from reservations.models import Reservation, ReservationSource, ReservationStatus
from reservations.services.slots import branch_zone

S = ReservationStatus


class LiveFloorBase(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, name="Valiasr")
        self.zone = branch_zone(self.branch)
        url = f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{self.branch.id}/"
        res = api(self.owner).put(url, {"version": 0, "floors": [layout(
            table("T2", seats=2),
            table("T4", seats=4),
            table("T6", seats=6, min_party=3),
            table("VIP", seats=8, bookable=False),
            table("B1", seats=4),
        )]}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.t = {row["code"]: row["id"] for row in res.data["floors"][0]["tables"]}
        self.now = timezone.now()
        self.live_url = f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{self.branch.id}/live/"
        self.walk_in_url = (
            f"/api/reservations/console-reservations/tenants/{self.tenant.id}/branches/{self.branch.id}/walk-ins/"
        )

    def reservation(self, minutes, *tables, status=S.CONFIRMED, guests=2, name="Sara"):
        """A reservation starting ``minutes`` from now (negative: already started)."""
        r = Reservation.objects.create(
            branch=self.branch, customer=make_user(), guest_name=name, guest_phone="0912",
            party_size=guests, status=status, reserved_at=self.now + timedelta(minutes=minutes),
        )
        r.tables.set([self.t[code] for code in tables])
        return r

    def order(self, code, status=OrderStatus.PREPARING):
        return Order.objects.create(
            branch=self.branch, order_type=OrderType.DINE_IN, payment_method=PaymentMethod.CASH,
            status=status, floor_table_id=self.t[code], table_code=code,
            order_number=f"T-{Order.objects.count() + 1}",
        )

    def live(self, user=None):
        res = api(user or self.owner).get(self.live_url)
        self.assertEqual(res.status_code, 200, res.content)
        return res.data, {str(row["id"]): row for row in res.data["tables"]}

    def row(self, rows, code):
        return rows[str(self.t[code])]


class LiveFloorTests(LiveFloorBase):
    def test_each_table_shows_what_is_happening_now(self):
        seated = self.reservation(-30, "T2", status=S.SEATED)
        late = self.reservation(-20, "T4", name="Late")
        soon = self.reservation(40, "T6", guests=4)
        later = self.reservation(180, "VIP", guests=6)
        self.order("VIP")
        self.order("VIP", status=OrderStatus.READY)
        self.reservation(-10, "B1", status=S.CANCELLED)
        self.reservation(-200, "B1", status=S.COMPLETED)
        self.order("B1", status=OrderStatus.COMPLETED)

        data, rows = self.live()
        local = [(self.now + timedelta(minutes=m)).astimezone(self.zone).strftime("%H:%M") for m in (0, 1)]
        self.assertIn(data["time"], local)
        t2, t4, t6, vip, b1 = (self.row(rows, c) for c in ("T2", "T4", "T6", "VIP", "B1"))
        self.assertEqual((t2["state"], t2["reservation"]["id"]), ("seated", seated.id))
        self.assertEqual((t4["state"], t4["reservation"]["id"], t4["reservation"]["late"]), ("due", late.id, True))
        self.assertEqual((t6["state"], t6["reservation"]["id"], t6["reservation"]["late"]), ("reserved", soon.id, False))
        self.assertEqual(t6["reservation"]["time"], soon.reserved_at.astimezone(self.zone).strftime("%H:%M"))
        self.assertEqual(t6["reservation"]["table_codes"], ["T6"])
        # Guests who ordered from the table's QR code sit there; its booking comes later.
        self.assertEqual((vip["state"], vip["reservation"], vip["next"]["id"]), ("seated", None, later.id))
        self.assertEqual(vip["orders"], {"open": 2, "ready": 1})
        # Cancelled, completed and closed orders leave the table free.
        self.assertEqual((b1["state"], b1["reservation"], b1["next"], b1["orders"]["open"]), ("free", None, None, 0))

    def test_a_late_reservation_is_due_until_seated_and_the_next_one_shows(self):
        self.reservation(-5, "T2")
        nxt = self.reservation(150, "T2")
        _, rows = self.live()
        t2 = self.row(rows, "T2")
        self.assertEqual((t2["state"], t2["reservation"]["late"], t2["next"]["id"]), ("due", False, nxt.id))

    def test_guests_seated_past_their_end_still_sit_there(self):
        r = self.reservation(-150, "T2", status=S.SEATED)
        self.assertLess(r.ends_at, self.now)
        _, rows = self.live()
        self.assertEqual(self.row(rows, "T2")["state"], "seated")

    def test_reservations_without_a_table_wait_for_one(self):
        soon = self.reservation(20)
        seated = self.reservation(-40, status=S.SEATED)
        self.reservation(120)
        data, _ = self.live()
        self.assertEqual([row["id"] for row in data["unplaced"]], [seated.id, soon.id])

    def test_staff_who_see_reservations_see_the_floor(self):
        support = make_user()
        assign_role(support, self.tenant, "support", branch=self.branch)
        self.live(support)
        self.assertEqual(api(make_user()).get(self.live_url).status_code, 403)

    def test_a_branch_without_a_floor_plan_has_no_tables(self):
        other = make_branch(self.tenant, name="Tajrish")
        self.assertEqual(live_floor(other)["tables"], [])


class WalkInTests(LiveFloorBase):
    def seat(self, *codes, guests=2, user=None, **extra):
        body = {"table_ids": [str(self.t[c]) for c in codes], "party_size": guests, **extra}
        return api(user or self.owner).post(self.walk_in_url, body, format="json")

    def test_walk_in_guests_sit_at_a_free_table_now(self):
        res = self.seat("B1", guests=3, guest_name="  Reza ")
        self.assertEqual(res.status_code, 201, res.content)
        r = Reservation.objects.get(pk=res.data["id"])
        self.assertEqual(
            (r.status, r.source, r.guest_name, r.customer_id, r.duration_minutes),
            (S.SEATED, ReservationSource.WALK_IN, "Reza", None, 120),
        )
        self.assertEqual(res.data["source"], "walk_in")
        self.assertEqual([t["code"] for t in res.data["tables"]], ["B1"])
        self.assertLess(abs((r.reserved_at - timezone.now()).total_seconds()), 60)
        _, rows = self.live()
        self.assertEqual(self.row(rows, "B1")["state"], "seated")
        # Not twice at one table.
        self.assertEqual(self.seat("B1").data["error"]["code"], "reservation_table_unavailable")

    def test_they_stay_until_the_tables_next_reservation(self):
        nxt = self.reservation(75, "T4")
        res = self.seat("T4", "T2", guests=5)
        self.assertEqual(res.status_code, 201, res.content)
        r = Reservation.objects.get(pk=res.data["id"])
        self.assertIn(r.duration_minutes, (74, 75))
        self.assertLessEqual(r.ends_at, nxt.reserved_at)
        # Too little time before the next one, or a table someone holds now.
        self.reservation(20, "T6")
        self.assertEqual(self.seat("T6", guests=4).data["error"]["code"], "reservation_table_unavailable")
        self.reservation(-10, "VIP")
        self.assertEqual(self.seat("VIP").data["error"]["code"], "reservation_table_unavailable")
        self.reservation(-10, "B1", status=S.NO_SHOW)
        self.assertEqual(self.seat("B1").status_code, 201)

    def test_only_this_branch_tables_and_only_staff_who_manage_reservations(self):
        other = make_branch(self.tenant, name="Tajrish")
        url = f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{other.id}/"
        plan = api(self.owner).put(url, {"version": 0, "floors": [layout(table("X1"))]}, format="json").data
        body = {"table_ids": [plan["floors"][0]["tables"][0]["id"]], "party_size": 2}
        self.assertEqual(
            api(self.owner).post(self.walk_in_url, body, format="json").data["error"]["code"], "table_not_found"
        )
        self.assertEqual(self.seat(guests=2).status_code, 400)
        support = make_user()
        assign_role(support, self.tenant, "support", branch=self.branch)
        self.assertEqual(self.seat("B1", user=support).status_code, 403)
        waiter = make_user()
        assign_role(waiter, self.tenant, "waiter", branch=self.branch)
        self.assertEqual(self.seat("B1", user=waiter).status_code, 201)
        self.assertFalse(Reservation.objects.filter(branch=other).exists())
