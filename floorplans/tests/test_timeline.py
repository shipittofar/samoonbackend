"""Phase 7: the staff's timeline, every reservation of a day by table."""
from datetime import datetime, time, timedelta

from floorplans.tests.test_floorplans import api
from floorplans.tests.test_live import LiveFloorBase, S
from orders.tests.test_console_websocket import make_user
from reservations.models import Reservation
from tenants.models import WorkingHour


class TimelineTests(LiveFloorBase):
    def setUp(self):
        super().setUp()
        self.day = (self.now.astimezone(self.zone) + timedelta(days=3)).date()
        self.url = f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{self.branch.id}/timeline/"

    def at(self, hh, mm=0, *tables, status=S.CONFIRMED, minutes=120, day=None):
        r = Reservation.objects.create(
            branch=self.branch, customer=make_user(), guest_name="Sara", guest_phone="0912", party_size=2,
            status=status, duration_minutes=minutes,
            reserved_at=datetime.combine(day or self.day, time(hh, mm), tzinfo=self.zone),
        )
        r.tables.set([self.t[code] for code in tables])
        return r

    def get(self, day=None, user=None):
        res = api(user or self.owner).get(self.url, {"date": (day or self.day).isoformat()})
        self.assertEqual(res.status_code, 200, res.content)
        return res.data, {str(row["id"]): row["bookings"] for row in res.data["tables"]}

    def test_reservations_by_table_in_order(self):
        late = self.at(19, 0, "T4")
        early = self.at(13, 30, "T4", "B1", status=S.PENDING)
        self.at(15, 0, "T2", status=S.CANCELLED)
        self.at(14, 0, "T2", day=self.day + timedelta(days=1))
        data, rows = self.get()
        t4 = rows[str(self.t["T4"])]
        self.assertEqual([b["id"] for b in t4], [early.id, late.id])
        self.assertEqual((t4[0]["time"], t4[0]["ends"]), ("13:30", "15:30"))
        self.assertEqual([b["id"] for b in rows[str(self.t["B1"])]], [early.id])
        # Cancelled ones and other days are left out.
        self.assertEqual(rows[str(self.t["T2"])], [])
        self.assertEqual(data["unplaced"], [])
        self.assertFalse(data["closed"])

    def test_window_is_the_opening_hours_widened_to_the_bookings(self):
        data, _ = self.get()
        # Default hours 12:00-22:00.
        self.assertEqual(data["start"], datetime.combine(self.day, time(12), tzinfo=self.zone))
        self.assertEqual(data["end"], datetime.combine(self.day, time(22), tzinfo=self.zone))
        self.at(10, 30, "T2")
        self.at(21, 15, "T4", minutes=90)
        data, _ = self.get()
        self.assertEqual(data["start"], datetime.combine(self.day, time(10), tzinfo=self.zone))
        self.assertEqual(data["end"], datetime.combine(self.day, time(23), tzinfo=self.zone))

    def test_closed_day_and_late_hours(self):
        WorkingHour.objects.create(branch=self.branch, day=self.day.weekday(), is_closed=True)
        data, _ = self.get()
        self.assertTrue(data["closed"])
        WorkingHour.objects.filter(branch=self.branch).update(
            is_closed=False, open_time=time(18), close_time=time(2),
        )
        data, _ = self.get()
        self.assertFalse(data["closed"])
        self.assertEqual(data["zone"], str(self.zone))
        self.assertEqual(data["end"], datetime.combine(self.day + timedelta(days=1), time(2), tzinfo=self.zone))

    def test_reservations_without_a_table_and_no_shows(self):
        loose = self.at(13, 0)
        gone = self.at(12, 0, "T2", status=S.NO_SHOW)
        data, rows = self.get()
        self.assertEqual([b["id"] for b in data["unplaced"]], [loose.id])
        self.assertEqual(rows[str(self.t["T2"])][0]["status"], S.NO_SHOW)
        self.assertEqual(rows[str(self.t["T2"])][0]["id"], gone.id)

    def test_today_by_default_and_access(self):
        res = api(self.owner).get(self.url)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["date"], self.now.astimezone(self.zone).date().isoformat())
        self.assertEqual(api(make_user()).get(self.url).status_code, 403)
        self.assertEqual(api(self.owner).get(self.url, {"date": "nope"}).status_code, 400)
