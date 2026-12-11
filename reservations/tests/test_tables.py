"""Phase 4: a branch with a floor plan is booked by table. A booking holds a
table that suits the party, the customer can change their reservation while a
fitting table is free, and staff can seat it at other (or several) tables."""
from datetime import datetime, time, timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from floorplans.tests.test_floorplans import api, layout, table
from notifications.models import Notification
from orders.tests.test_console_websocket import assign_role, make_branch, make_tenant_with_owner, make_user
from reservations.models import Reservation, ReservationStatus
from reservations.services.slots import branch_zone


class TableBookingBase(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        # No working hours: 12:00-22:00 with 30-minute slots, 120-minute stays.
        self.branch = make_branch(self.tenant, name="Valiasr")
        self.zone = branch_zone(self.branch)
        self.day = timezone.now().astimezone(self.zone).date() + timedelta(days=2)
        self.customer = make_user()
        plan = self.save_plan([layout(
            table("T2", seats=2),
            table("T4", seats=4),
            table("T6", seats=6, min_party=3),
            table("VIP", seats=8, bookable=False),
        )])
        self.floor = plan["floors"][0]
        self.t = {row["code"]: row["id"] for row in self.floor["tables"]}

    def save_plan(self, floors, version=0):
        url = f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{self.branch.id}/"
        res = api(self.owner).put(url, {"version": version, "floors": floors}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        return res.data

    def at(self, hour, minute=0):
        return datetime.combine(self.day, time(hour, minute), tzinfo=self.zone)

    def book(self, at="19:00", guests=2, *, customer=None, **extra):
        body = {
            "branch_id": str(self.branch.id), "guest_name": "Sara", "guest_phone": "09120000000",
            "party_size": guests, "date": self.day.isoformat(), "time": at, **extra,
        }
        return api(customer or make_user()).post("/api/reservations/", body, format="json")

    def booked(self, *args, **kwargs):
        res = self.book(*args, **kwargs)
        self.assertEqual(res.status_code, 201, res.content)
        return res.data

    def codes(self, data):
        return [row["code"] for row in data["tables"]]

    def free_tables(self, at="19:00", guests=2):
        res = api().get("/api/reservations/available-tables/", {
            "branch_id": str(self.branch.id), "date": self.day.isoformat(), "time": at, "guests": guests,
        })
        self.assertEqual(res.status_code, 200, res.content)
        return [row["code"] for row in res.data]

    def slot(self, at, guests):
        res = api().get("/api/reservations/available-slots/", {
            "branch_id": str(self.branch.id), "date": self.day.isoformat(), "guests": guests, "detail": 1,
        })
        return next(s["status"] for s in res.data if s["time"] == at)

    def legacy(self, hour, guests=2, *, tables=()):
        """A reservation made outside the booking flow (before the floor plan)."""
        r = Reservation.objects.create(
            branch=self.branch, customer=make_user(), guest_name="Old", guest_phone="0912",
            party_size=guests, status=ReservationStatus.CONFIRMED, reserved_at=self.at(hour),
        )
        r.tables.set(tables)
        return r


class BookingByTableTests(TableBookingBase):
    def test_each_booking_takes_the_best_free_table_that_suits_it(self):
        self.assertEqual(self.codes(self.booked(guests=2)), ["T2"])
        # Not one reservation at a time any more: the next pair gets the next table.
        self.assertEqual(self.codes(self.booked(guests=2)), ["T4"])
        # T6 is for 3 or more and VIP is not offered online: no table for a third pair.
        self.assertEqual(self.slot("19:00", 2), "full")
        self.assertEqual(self.book(guests=2).data["error"]["code"], "reservation_time_unavailable")
        self.assertEqual(self.slot("19:00", 3), "available")
        self.assertEqual(self.codes(self.booked(guests=5)), ["T6"])
        # After the stay (120 minutes) the tables are free again.
        self.assertEqual(self.slot("21:00", 2), "available")
        self.assertEqual(self.slot("20:30", 2), "full")

    def test_a_party_no_table_suits_gets_no_time(self):
        self.assertEqual(self.slot("19:00", 7), "full")
        self.assertEqual(self.free_tables(guests=7), [])

    def test_guests_may_choose_a_free_table(self):
        self.assertEqual(self.free_tables(guests=2), ["T2", "T4"])
        self.assertEqual(self.free_tables(guests=4), ["T4", "T6"])
        self.assertEqual(self.codes(self.booked(guests=2, table_id=self.t["T4"])), ["T4"])
        self.assertEqual(self.free_tables(guests=2), ["T2"])
        for taken in (self.t["T4"], self.t["VIP"], self.t["T6"]):  # taken, not online, too big
            self.assertEqual(
                self.book(guests=2, table_id=taken).data["error"]["code"], "reservation_table_unavailable"
            )

    def test_a_reservation_without_a_table_still_takes_a_place(self):
        self.legacy(19, guests=2)
        # It is counted at T2, the table that suits it best.
        self.assertEqual(self.free_tables(guests=2), ["T4"])
        self.assertEqual(self.free_tables(guests=4), ["T4", "T6"])
        self.legacy(19, guests=4)
        self.assertEqual(self.free_tables(guests=2), [])
        self.assertEqual(self.slot("19:00", 2), "full")

    def test_a_branch_without_a_floor_plan_books_as_before(self):
        other = make_branch(self.tenant, name="Tajrish")
        body = {
            "branch_id": str(other.id), "guest_name": "Sara", "guest_phone": "09120000000",
            "party_size": 2, "date": self.day.isoformat(), "time": "19:00",
        }
        first = api(make_user()).post("/api/reservations/", body, format="json")
        self.assertEqual((first.status_code, first.data["tables"]), (201, []))
        # One reservation at a time, as before floor plans.
        again = api(make_user()).post("/api/reservations/", body, format="json")
        self.assertEqual(again.data["error"]["code"], "reservation_time_unavailable")


class CustomerChangeTests(TableBookingBase):
    def setUp(self):
        super().setUp()
        data = self.booked(guests=2, customer=self.customer)
        self.r = Reservation.objects.get(id=data["id"])

    def change(self, user=None, **body):
        with self.captureOnCommitCallbacks(execute=True):
            return api(user or self.customer).patch(f"/api/reservations/{self.r.id}/", body, format="json")

    def test_more_guests_move_to_a_table_that_suits_them_and_the_business_is_told(self):
        self.assertTrue(api(self.customer).get("/api/reservations/").data["results"][0]["can_edit"])
        res = self.change(party_size=4)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.data["party_size"], self.codes(res.data)), (4, ["T4"]))
        n = Notification.objects.get(recipient=self.owner, type="reservation_changed_by_customer")
        self.assertEqual((n.data["party_size"], n.data["tables"]), (4, "T4"))

        # A new time keeps the table while it is free there.
        res = self.change(time="20:00")
        self.assertEqual((res.data["local_time"], self.codes(res.data)), ("20:00", ["T4"]))
        self.assertTrue(Notification.objects.filter(type="reservation_moved_by_customer").exists())

    def test_choosing_a_table(self):
        res = self.change(party_size=4, table_id=self.t["T6"])
        self.assertEqual(self.codes(res.data), ["T6"])
        self.booked(guests=2)  # someone else takes T2 at 19:00
        self.assertEqual(self.change(table_id=self.t["T2"]).data["error"]["code"], "reservation_table_unavailable")
        # null: any free table that suits them; T6 is for 3 or more, T2 is taken.
        res = self.change(party_size=2, table_id=None)
        self.assertEqual(self.codes(res.data), ["T4"])

    def test_refused_when_no_table_is_free_or_too_big(self):
        self.booked(guests=4)  # T4
        self.booked(guests=5)  # T6
        self.assertEqual(self.change(party_size=4).data["error"]["code"], "reservation_time_unavailable")
        self.assertEqual(self.change(party_size=7).data["error"]["code"], "reservation_time_unavailable")
        self.r.refresh_from_db()
        self.assertEqual((self.r.party_size, [t.code for t in self.r.tables.all()]), (2, ["T2"]))

    def test_its_own_table_does_not_block_it(self):
        self.booked(guests=2)  # T4: every table for a pair is now taken at 19:00
        self.assertEqual(self.slot("19:00", 2), "full")
        own = api(self.customer).get(
            f"/api/reservations/{self.r.id}/change-slots/", {"date": self.day.isoformat(), "guests": 2}
        )
        self.assertEqual(next(s["status"] for s in own.data if s["time"] == "19:00"), "available")
        tables = api(self.customer).get(
            f"/api/reservations/{self.r.id}/change-tables/",
            {"date": self.day.isoformat(), "time": "19:00", "guests": 2},
        )
        self.assertEqual([row["code"] for row in tables.data], ["T2"])
        self.assertEqual(self.change(notes="By the window, please").status_code, 200)
        self.assertFalse(Notification.objects.filter(type="reservation_changed_by_customer").exists())

    def test_only_ones_own_open_reservation(self):
        self.assertEqual(self.change(user=make_user(), party_size=3).status_code, 404)
        self.assertEqual(
            api(make_user()).get(
                f"/api/reservations/{self.r.id}/change-slots/", {"date": self.day.isoformat(), "guests": 2}
            ).status_code,
            404,
        )
        Reservation.objects.filter(id=self.r.id).update(status=ReservationStatus.CANCELLED)
        self.assertEqual(self.change(party_size=3).data["error"]["code"], "reservation_not_movable")
        self.assertFalse(api(self.customer).get("/api/reservations/").data["results"][0]["can_edit"])


class StaffTablesTests(TableBookingBase):
    def setUp(self):
        super().setUp()
        self.r = Reservation.objects.get(id=self.booked(guests=6)["id"])  # T6
        self.url = f"/api/reservations/console-reservations/tenants/{self.tenant.id}/{self.r.id}/tables/"

    def test_staff_see_every_table_and_join_tables(self):
        self.booked(guests=2)  # T2
        rows = {row["code"]: row for row in api(self.owner).get(self.url).data}
        self.assertEqual(set(rows), {"T2", "T4", "T6", "VIP"})
        self.assertEqual((rows["T6"]["selected"], rows["T6"]["free"], rows["T6"]["suits"]), (True, True, True))
        # VIP seats eight: it suits them, but is never offered online.
        self.assertEqual((rows["T2"]["free"], rows["VIP"]["bookable"], rows["VIP"]["suits"]), (False, False, True))
        self.assertEqual(rows["T2"]["suits"], False)

        res = api(self.owner).put(self.url, {"table_ids": [self.t["T4"], self.t["VIP"]]}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(self.codes(res.data), ["T4", "VIP"])
        # T6 is free for others again.
        self.assertEqual(self.free_tables(guests=3), ["T6"])

        taken = api(self.owner).put(self.url, {"table_ids": [self.t["T2"]]}, format="json")
        self.assertEqual(taken.data["error"]["code"], "reservation_table_unavailable")
        cleared = api(self.owner).put(self.url, {"table_ids": []}, format="json")
        self.assertEqual(cleared.data["tables"], [])

    def test_only_this_branch_tables_and_only_managers(self):
        other = make_branch(self.tenant, name="Tajrish")
        url = f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{other.id}/"
        plan = api(self.owner).put(url, {"version": 0, "floors": [layout(table("X1"))]}, format="json").data
        foreign = plan["floors"][0]["tables"][0]["id"]
        self.assertEqual(
            api(self.owner).put(self.url, {"table_ids": [foreign]}, format="json").data["error"]["code"],
            "table_not_found",
        )
        # Support staff may look, not seat (waiters may: they manage reservations).
        support = make_user()
        assign_role(support, self.tenant, "support", branch=self.branch)
        self.assertEqual(api(support).get(self.url).status_code, 200)
        self.assertEqual(api(support).put(self.url, {"table_ids": [self.t["T4"]]}, format="json").status_code, 403)
        waiter = make_user()
        assign_role(waiter, self.tenant, "waiter", branch=self.branch)
        self.assertEqual(api(waiter).put(self.url, {"table_ids": [self.t["T4"]]}, format="json").status_code, 200)

    def test_a_longer_stay_needs_its_table_free(self):
        self.legacy(21, guests=6, tables=[self.t["T6"]])
        detail = api(self.owner).get(f"/api/reservations/console-reservations/tenants/{self.tenant.id}/{self.r.id}/")
        self.assertEqual(detail.data["max_duration_minutes"], 120)

    def test_removing_a_table_seats_its_reservations_elsewhere(self):
        pair = Reservation.objects.get(id=self.booked(guests=2)["id"])  # T2
        floor = {**self.floor, "tables": [t for t in self.floor["tables"] if t["code"] != "T2"]}
        self.save_plan([floor], version=1)
        self.assertEqual([t.code for t in pair.tables.all()], ["T4"])
        # Nothing left that suits them: kept, without a table.
        floor["tables"] = [t for t in floor["tables"] if t["code"] not in ("T4",)]
        self.save_plan([floor], version=2)
        self.assertEqual(list(pair.tables.all()), [])
        self.assertEqual([t.code for t in self.r.tables.all()], ["T6"])
