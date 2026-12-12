"""Phase 7: the waitlist. Walk-ins wait at the door for a free table; online
guests wait for a full time. Staff call, seat or book; nothing is given away
without them."""
from datetime import datetime, time, timedelta

from django.utils import timezone

from floorplans.tests.test_floorplans import api
from floorplans.tests.test_live import LiveFloorBase, S
from notifications.models import Notification
from orders.tests.test_console_websocket import make_branch, make_tenant_with_owner, make_user
from reservations.models import Reservation, ReservationSource, WaitlistEntry, WaitlistSource, WaitlistStatus
from reservations.services.waitlist import expire_past, position

W = WaitlistStatus


def kinds(user):
    return list(Notification.objects.filter(recipient=user).values_list("type", flat=True))


class WaitlistBase(LiveFloorBase):
    def setUp(self):
        super().setUp()
        base = f"/api/reservations/console-reservations/tenants/{self.tenant.id}/"
        self.list_url = f"{base}branches/{self.branch.id}/waitlist/"
        self.action = lambda entry, name: f"{base}waitlist/{entry}/{name}/"
        self.guest = make_user()
        self.day = (self.now.astimezone(self.zone) + timedelta(days=2)).date()
        self.wanted = datetime.combine(self.day, time(19), tzinfo=self.zone)

    def staff_list(self, user=None, **params):
        res = api(user or self.owner).get(self.list_url, params)
        self.assertEqual(res.status_code, 200, res.content)
        return res.data

    def fits(self, data, entry_id):
        row = next(e for e in data["entries"] if str(e["id"]) == str(entry_id))
        return [t["code"] for t in row["fits"]]

    def post(self, url, body=None, user=None):
        with self.captureOnCommitCallbacks(execute=True):
            return api(user or self.owner).post(url, body or {}, format="json")

    def fill(self, at, *codes):
        """Book these tables at ``at`` so that time is full for two guests."""
        for code in codes:
            r = Reservation.objects.create(
                branch=self.branch, customer=make_user(), guest_name="X", guest_phone="1", party_size=2,
                status=S.CONFIRMED, reserved_at=at,
            )
            r.tables.set([self.t[code]])

    def join(self, user=None, **over):
        body = {
            "branch_id": str(self.branch.id), "date": self.day.isoformat(), "time": "19:00", "party_size": 2,
            "guest_name": "Sara", "guest_phone": "0912", **over,
        }
        return self.post("/api/reservations/waitlist/", body, user=user or self.guest)


class WalkInWaitlistTests(WaitlistBase):
    def test_add_list_fits_call_seat(self):
        res = self.post(self.list_url, {"party_size": 2, "guest_name": "Reza", "guest_phone": "0935"})
        self.assertEqual(res.status_code, 201, res.content)
        entry = res.data["id"]
        self.assertEqual((res.data["source"], res.data["status"], res.data["wanted_time"]), ("walk_in", "waiting", None))

        # Seated guests (also past their end) and a table with an open order are busy.
        self.reservation(-200, "T2", status=S.SEATED)
        self.order("B1")
        data = self.staff_list()
        # Best fit first; tables not offered online count; T6 needs 3 guests.
        self.assertEqual(self.fits(data, entry), ["T4", "VIP"])
        # A table booked in 20 minutes is too soon to sit.
        self.reservation(20, "T4")
        self.assertEqual(self.fits(self.staff_list(), entry), ["VIP"])

        res = self.post(self.action(entry, "call"), {"table_id": str(self.t["VIP"])})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.data["status"], res.data["called_table_code"]), ("called", "VIP"))

        res = self.post(self.action(entry, "seat"), {"table_ids": [str(self.t["VIP"])]})
        self.assertEqual(res.status_code, 200, res.content)
        reservation = Reservation.objects.get(pk=res.data["reservation_id"])
        self.assertEqual((reservation.status, reservation.source, reservation.guest_name), (S.SEATED, ReservationSource.WALK_IN, "Reza"))
        self.assertEqual(list(reservation.tables.values_list("code", flat=True)), ["VIP"])
        self.assertEqual(self.staff_list()["entries"], [])
        self.assertEqual(self.staff_list()["done"], {"seated": 1})
        # Done is done.
        self.assertEqual(self.post(self.action(entry, "remove")).status_code, 400)

    def test_remove_and_seat_at_a_taken_table(self):
        entry = self.post(self.list_url, {"party_size": 4}).data["id"]
        self.reservation(-10, "T4", status=S.SEATED)
        res = self.post(self.action(entry, "seat"), {"table_ids": [str(self.t["T4"])]})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["error"]["code"], "reservation_table_unavailable")
        self.assertEqual(WaitlistEntry.objects.get(pk=entry).status, W.WAITING)
        self.assertEqual(self.post(self.action(entry, "remove")).data["status"], "left")

    def test_access(self):
        entry = self.post(self.list_url, {"party_size": 2}).data["id"]
        stranger = make_user()
        self.assertEqual(api(stranger).get(self.list_url).status_code, 403)
        self.assertEqual(self.post(self.action(entry, "remove"), user=stranger).status_code, 403)
        other_owner, other_tenant = make_tenant_with_owner()
        make_branch(other_tenant)
        url = f"/api/reservations/console-reservations/tenants/{other_tenant.id}/waitlist/{entry}/remove/"
        self.assertEqual(self.post(url, user=other_owner).status_code, 404)
        # Book is for online guests only.
        self.assertEqual(self.post(self.action(entry, "book"), {"table_id": str(self.t["T2"])}).status_code, 400)


class OnlineWaitlistTests(WaitlistBase):
    def test_join_a_full_time_and_get_a_freed_table(self):
        # T6 needs 3 guests and VIP is not offered online: T2, T4 and B1 fill 19:00 for two.
        self.fill(self.wanted, "T2", "T4", "B1")
        res = self.join()
        self.assertEqual(res.status_code, 201, res.content)
        entry = res.data["id"]
        self.assertEqual((res.data["wanted_time"], res.data["position"], res.data["branch_name"]), ("19:00", 1, "Valiasr"))
        self.assertIn("waitlist_joined", kinds(self.owner))
        self.assertEqual(self.join().data["error"]["code"], "waitlist_already_joined")

        data = self.staff_list(date=self.day.isoformat())
        # At 19:00 only VIP (staff may use it) is free.
        self.assertEqual(self.fits(data, entry), ["VIP"])
        Reservation.objects.filter(tables=self.t["T4"]).update(status=S.CANCELLED)
        self.assertEqual(self.fits(self.staff_list(date=self.day.isoformat()), entry), ["T4", "VIP"])

        # Walk-in actions are for when their time has come.
        self.assertEqual(self.post(self.action(entry, "call")).status_code, 400)
        res = self.post(self.action(entry, "book"), {"table_id": str(self.t["T2"])})
        self.assertEqual(res.data["error"]["code"], "reservation_table_unavailable")
        res = self.post(self.action(entry, "book"), {"table_id": str(self.t["T4"])})
        self.assertEqual(res.status_code, 200, res.content)
        reservation = Reservation.objects.get(pk=res.data["reservation_id"])
        self.assertEqual(
            (reservation.customer, reservation.status, reservation.reserved_at, reservation.source),
            (self.guest, S.CONFIRMED, self.wanted, ReservationSource.ONLINE),
        )
        self.assertIn("waitlist_booked", kinds(self.guest))
        self.assertEqual(api(self.guest).get("/api/reservations/waitlist/").data, [])

    def test_only_full_times(self):
        self.assertEqual(self.join().data["error"]["code"], "waitlist_time_open")
        self.assertEqual(self.join(time="03:00").data["error"]["code"], "waitlist_time_unavailable")
        self.branch.reservations_enabled = False
        self.branch.save(update_fields=["reservations_enabled"])
        self.fill(self.wanted, "T2", "T4", "B1")
        self.assertEqual(self.join().data["error"]["code"], "reservations_disabled")

    def test_leave_and_place_in_line(self):
        self.fill(self.wanted, "T2", "T4", "B1")
        first = self.join().data["id"]
        other = make_user()
        second = self.join(user=other).data
        self.assertEqual(second["position"], 2)
        self.assertEqual(self.post(f"/api/reservations/waitlist/{first}/leave/", user=other).status_code, 404)
        self.assertEqual(self.post(f"/api/reservations/waitlist/{first}/leave/", user=self.guest).data["status"], "left")
        self.assertEqual(position(WaitlistEntry.objects.get(pk=second["id"])), 1)
        self.assertEqual(api(other).get("/api/reservations/waitlist/").data[0]["position"], 1)

    def test_guests_whose_time_has_come_are_called_and_seated(self):
        entry = WaitlistEntry.objects.create(
            branch=self.branch, customer=self.guest, source=WaitlistSource.ONLINE,
            day=self.now.astimezone(self.zone).date(), wanted_at=self.now + timedelta(minutes=30), party_size=2,
            guest_name="Sara",
        )
        self.assertEqual(self.fits(self.staff_list(), entry.id), ["T2", "T4", "B1", "VIP"])
        res = self.post(self.action(entry.id, "call"), {"table_id": str(self.t["T2"])})
        self.assertEqual(res.status_code, 200, res.content)
        note = Notification.objects.get(recipient=self.guest, type="waitlist_called")
        self.assertEqual(note.data["table"], "T2")
        res = self.post(self.action(entry.id, "seat"), {"table_ids": [str(self.t["T2"])]})
        self.assertEqual(Reservation.objects.get(pk=res.data["reservation_id"]).customer, self.guest)


class WaitlistExpiryTests(WaitlistBase):
    def test_days_that_are_over_expire(self):
        today = self.now.astimezone(self.zone).date()
        old = WaitlistEntry.objects.create(
            branch=self.branch, source=WaitlistSource.WALK_IN, day=today - timedelta(days=1), party_size=2,
        )
        called = WaitlistEntry.objects.create(
            branch=self.branch, source=WaitlistSource.WALK_IN, day=today - timedelta(days=3), party_size=2,
            status=W.CALLED,
        )
        now = WaitlistEntry.objects.create(branch=self.branch, source=WaitlistSource.WALK_IN, day=today, party_size=2)
        self.assertEqual(expire_past(timezone.now()), 2)
        for entry, status in ((old, W.EXPIRED), (called, W.EXPIRED), (now, W.WAITING)):
            entry.refresh_from_db()
            self.assertEqual(entry.status, status)
