"""Phase 6: how a branch's tables were used over some days."""
from datetime import datetime, time, timedelta

from django.utils import timezone

from floorplans.tests.test_floorplans import api
from floorplans.tests.test_live import LiveFloorBase
from orders.tests.test_console_websocket import assign_role, make_user
from reservations.models import Reservation, ReservationSource, ReservationStatus

S = ReservationStatus


class TableStatsTests(LiveFloorBase):
    def setUp(self):
        super().setUp()
        today = timezone.now().astimezone(self.zone).date()
        self.day1, self.day2 = today - timedelta(days=10), today - timedelta(days=9)
        self.url = f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{self.branch.id}/stats/"

    def visit(self, day, hour, guests, *codes, minutes=120, status=S.COMPLETED, source=ReservationSource.ONLINE):
        r = Reservation.objects.create(
            branch=self.branch, customer=None, guest_name="G", guest_phone="", party_size=guests, status=status,
            source=source, duration_minutes=minutes,
            reserved_at=datetime.combine(day, time(hour), tzinfo=self.zone),
        )
        r.tables.set([self.t[c] for c in codes])
        return r

    def stats(self, user=None, **params):
        query = {"date_from": self.day1.isoformat(), "date_to": self.day2.isoformat(), **params}
        res = api(user or self.owner).get(self.url, query)
        self.assertEqual(res.status_code, 200, res.content)
        return res.data, {row["code"]: row for row in res.data["tables"]}

    def test_each_table_visits_guests_time_taken_and_seats_filled(self):
        self.visit(self.day1, 19, 2, "T2")
        self.visit(self.day2, 13, 1, "T2", minutes=60, source=ReservationSource.WALK_IN)
        # A large party at two tables put together: guests shared by seats.
        self.visit(self.day1, 20, 8, "T4", "T6")
        self.visit(self.day2, 19, 4, "T4", status=S.NO_SHOW)
        self.visit(self.day2, 19, 4, "T4", status=S.CANCELLED)
        # Without a table: totals only; it runs past closing (22:00).
        self.visit(self.day2, 21, 3)

        data, rows = self.stats()
        # No working hours set: 12:00-22:00, two days.
        self.assertEqual((data["open_days"], data["open_minutes"]), (2, 1200))
        t2, t4, t6 = rows["T2"], rows["T4"], rows["T6"]
        self.assertEqual(
            (t2["visits"], t2["guests"], t2["walk_ins"], t2["occupied_minutes"], t2["occupancy"], t2["turns_per_day"], t2["seat_fill"]),
            (2, 3, 1, 180, 0.15, 1.0, 0.75),
        )
        self.assertEqual((t4["visits"], t4["guests"], t4["no_shows"], t4["occupancy"], t4["seat_fill"]), (1, 3, 1, 0.1, 0.8))
        self.assertEqual((t6["guests"], t6["seat_fill"]), (5, 0.8))
        self.assertEqual((rows["B1"]["visits"], rows["B1"]["occupancy"]), (0, 0.0))
        self.assertEqual(
            data["totals"],
            {"visits": 4, "guests": 14, "no_shows": 1, "walk_ins": 1, "occupancy": 0.07, "average_party": 3.5},
        )
        self.assertEqual(
            [(h["hour"], h["visits"], h["guests"]) for h in data["hours"]],
            [(13, 1, 1), (19, 1, 2), (20, 1, 8), (21, 1, 3)],
        )

    def test_time_counts_only_while_open_and_not_ahead_of_now(self):
        self.visit(self.day1, 21, 2, "T2")
        _, rows = self.stats()
        self.assertEqual(rows["T2"]["occupied_minutes"], 60)
        # Today's hours not reached yet count nothing.
        today = timezone.now().astimezone(self.zone).date()
        data, _ = self.stats(date_from=today.isoformat(), date_to=(today + timedelta(days=3)).isoformat())
        self.assertLessEqual(data["open_minutes"], 600)

    def test_range_defaults_and_limits(self):
        res = api(self.owner).get(self.url)
        self.assertEqual(res.status_code, 200, res.content)
        today = timezone.now().astimezone(self.zone).date()
        self.assertEqual((res.data["from"], res.data["to"]), (today - timedelta(days=29), today))
        self.assertEqual(api(self.owner).get(self.url, {"date_from": self.day1.isoformat()}).status_code, 400)
        far = {"date_from": (self.day1 - timedelta(days=100)).isoformat(), "date_to": self.day1.isoformat()}
        self.assertEqual(api(self.owner).get(self.url, far).status_code, 400)
        back = {"date_from": self.day2.isoformat(), "date_to": self.day1.isoformat()}
        self.assertEqual(api(self.owner).get(self.url, back).status_code, 400)
        week = api(self.owner).get(self.url, {"days": 7}).data
        self.assertEqual((week["from"], week["to"]), (today - timedelta(days=6), today))
        self.assertEqual(api(self.owner).get(self.url, {"days": 93}).status_code, 400)
        self.assertEqual(api(self.owner).get(self.url, {"days": 7, **back}).status_code, 400)

    def test_staff_who_see_reservations_see_the_stats(self):
        support = make_user()
        assign_role(support, self.tenant, "support", branch=self.branch)
        self.stats(support)
        self.assertEqual(api(make_user()).get(self.url).status_code, 403)
