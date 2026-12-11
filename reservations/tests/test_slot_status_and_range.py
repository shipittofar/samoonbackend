"""Phase 0: a booked time shows as taken, and the console lists any range of days."""
from datetime import datetime, time, timedelta

from orders.tests.test_console_websocket import make_branch, make_user
from reservations.models import Reservation, ReservationStatus
from reservations.services import rules
from reservations.services.slots import SlotStatus, branch_zone, day_slots
from reservations.tests.test_booking_and_console import Base, api


class SlotStatusTests(Base):
    def setUp(self):
        super().setUp()
        rules.save_branch_rules(self.branch, {"slot_minutes": 60, "duration_minutes": 60}, actor=None)

    def detail(self, **params):
        res = self.slots(detail=1, **params)
        self.assertEqual(res.status_code, 200, res.content)
        return {row["time"]: row["status"] for row in res.data}

    def test_booked_time_is_full_without_any_limit(self):
        self.assertEqual(self.book(time="19:00").status_code, 201)
        got = self.detail()
        self.assertEqual(got["19:00"], SlotStatus.FULL)
        self.assertEqual((got["18:00"], got["20:00"]), (SlotStatus.AVAILABLE, SlotStatus.AVAILABLE))
        self.assertEqual(len(got), 10)  # 12:00..21:00: taken times stay in the list
        self.assertNotIn("19:00", self.slots().data)  # the plain list keeps its shape
        self.assertEqual(self.book(make_user(), time="19:00").status_code, 400)

    def test_cancelled_reservation_frees_the_time(self):
        Reservation.objects.filter(id=self.book(time="19:00").data["id"]).update(status=ReservationStatus.CANCELLED)
        self.assertEqual(self.detail()["19:00"], SlotStatus.AVAILABLE)

    def test_guest_capacity_replaces_the_default(self):
        self.branch.max_capacity = 10
        self.branch.save()
        self.assertEqual(self.book(time="19:00").status_code, 201)
        self.assertEqual(self.book(make_user(), time="19:00", party_size=8).status_code, 201)
        self.assertEqual(self.detail()["19:00"], SlotStatus.FULL)
        self.assertEqual(self.detail(guests=1)["18:00"], SlotStatus.AVAILABLE)

    def test_too_soon_is_past(self):
        zone = branch_zone(self.branch)
        now = datetime.combine(self.day, time(15, 30), tzinfo=zone)
        got = {at.strftime("%H:%M"): status for at, status in day_slots(self.branch, self.day, now=now)}
        # 60 minutes lead time: 16:00 is too soon, 17:00 is the first free one.
        self.assertEqual((got["12:00"], got["16:00"], got["17:00"]), (SlotStatus.PAST, SlotStatus.PAST, SlotStatus.AVAILABLE))

    def test_unbookable_day_is_empty(self):
        self.day -= timedelta(days=10)
        self.assertEqual(self.detail(), {})


class ConsoleRangeTests(Base):
    def setUp(self):
        super().setUp()
        self.url = f"/api/reservations/console-reservations/tenants/{self.tenant.id}/"
        zone = branch_zone(self.branch)
        self.rows = {}
        for offset in (0, 1, 5):
            day = self.day + timedelta(days=offset)
            # 23:30 local: already the next day in UTC.
            self.rows[offset] = Reservation.objects.create(
                branch=self.branch, customer=self.customer, guest_name="Ali", guest_phone="0912", party_size=2,
                reserved_at=datetime.combine(day, time(23, 30), tzinfo=zone), status=ReservationStatus.PENDING,
            )

    def ids(self, **params):
        res = api(self.owner).get(self.url, params)
        self.assertEqual(res.status_code, 200, res.content)
        return [row["id"] for row in res.data["results"]]

    def test_from_onwards_in_time_order(self):
        self.assertEqual(
            self.ids(date_from=self.day.isoformat()),
            [str(self.rows[o].id) for o in (0, 1, 5)],
        )
        self.assertEqual(self.ids(date_from=(self.day + timedelta(days=1)).isoformat()), [str(self.rows[1].id), str(self.rows[5].id)])

    def test_closed_range_and_single_day(self):
        both = self.ids(date_from=self.day.isoformat(), date_to=(self.day + timedelta(days=1)).isoformat())
        self.assertEqual(both, [str(self.rows[0].id), str(self.rows[1].id)])
        self.assertEqual(self.ids(date=(self.day + timedelta(days=5)).isoformat()), [str(self.rows[5].id)])
        self.assertEqual(self.ids(date_to=self.day.isoformat()), [str(self.rows[0].id)])

    def test_each_branch_uses_its_own_day(self):
        london = make_branch(self.tenant, name="London")
        london.time_zone = "Europe/London"
        london.save()
        # 23:30 in London is the next day in Tehran: it still counts as London's day.
        late = Reservation.objects.create(
            branch=london, customer=self.customer, guest_name="Bo", guest_phone="0912", party_size=2,
            reserved_at=datetime.combine(self.day, time(23, 30), tzinfo=branch_zone(london)),
        )
        got = self.ids(date=self.day.isoformat())
        self.assertIn(str(late.id), got)
        self.assertIn(str(self.rows[0].id), got)

    def test_backwards_range_is_refused(self):
        res = api(self.owner).get(
            self.url, {"date_from": self.day.isoformat(), "date_to": (self.day - timedelta(days=1)).isoformat()}
        )
        self.assertEqual(res.status_code, 400)
