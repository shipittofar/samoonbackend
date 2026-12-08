"""A customer moves their own open reservation (e.g. running late on a day route)."""
from datetime import datetime, time, timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from notifications.models import Notification
from orders.tests.test_console_websocket import make_branch, make_tenant_with_owner, make_user
from reservations.models import Reservation, ReservationStatus
from reservations.services.slots import branch_zone


class RescheduleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, name="Valiasr")  # no hours: 12:00-22:00, 30-minute slots
        self.customer = make_user()
        self.zone = branch_zone(self.branch)
        self.day = timezone.now().astimezone(self.zone).date() + timedelta(days=2)
        self.client = APIClient()
        self.client.force_authenticate(self.customer)

    def make(self, hour, minute=0, *, customer=None, status=ReservationStatus.CONFIRMED, party=2):
        return Reservation.objects.create(
            branch=self.branch, customer=customer or self.customer, guest_name="Sara", guest_phone="0912",
            party_size=party, status=status, reminder_sent_at=timezone.now(),
            reserved_at=datetime.combine(self.day, time(hour, minute), tzinfo=self.zone),
        )

    def move(self, r, at, **extra):
        return self.client.post(f"/api/reservations/{r.id}/reschedule/", {"time": at, **extra}, format="json")

    def test_moves_to_a_free_time_keeps_status_and_tells_the_business(self):
        r = self.make(13, 30)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.move(r, "14:00")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.data["local_date"], res.data["local_time"], res.data["status"]), (self.day.isoformat(), "14:00", "confirmed"))
        r.refresh_from_db()
        self.assertEqual(r.reserved_at, datetime.combine(self.day, time(14), tzinfo=self.zone))
        self.assertEqual(r.ends_at, r.reserved_at + timedelta(minutes=r.duration_minutes))
        self.assertIsNone(r.reminder_sent_at)
        n = Notification.objects.get(recipient=self.owner, type="reservation_moved_by_customer")
        self.assertEqual((n.data["previous"], n.data["when"]), (f"{self.day.isoformat()} 13:30", f"{self.day.isoformat()} 14:00"))

    def test_its_own_time_does_not_block_a_small_move(self):
        self.branch.max_capacity = 2
        self.branch.save()
        r = self.make(13, 0, party=2)  # the branch is full only because of this reservation
        self.assertEqual(self.move(r, "13:30").status_code, 200)

    def test_refuses_a_full_or_unoffered_time(self):
        self.branch.max_capacity = 3
        self.branch.save()
        self.make(15, customer=make_user(), party=2)
        r = self.make(13)
        for bad in ("15:00", "13:10", "23:00"):
            self.assertEqual(self.move(r, bad).status_code, 400, bad)
        r.refresh_from_db()
        self.assertEqual(r.reserved_at.astimezone(self.zone).time(), time(13))

    def test_only_own_open_future_reservations(self):
        theirs = self.make(13, customer=make_user())
        self.assertEqual(self.move(theirs, "14:00").status_code, 404)
        for status in (ReservationStatus.SEATED, ReservationStatus.CANCELLED, ReservationStatus.COMPLETED):
            self.assertEqual(self.move(self.make(13, status=status), "14:00").status_code, 400, status)
        past = Reservation.objects.create(
            branch=self.branch, customer=self.customer, guest_name="S", guest_phone="1", party_size=2,
            status=ReservationStatus.CONFIRMED, reserved_at=timezone.now() - timedelta(minutes=5),
        )
        self.assertEqual(self.move(past, "20:00").status_code, 400)
        self.assertEqual(APIClient().post(f"/api/reservations/{theirs.id}/reschedule/", {"time": "14:00"}).status_code, 401)

    def test_other_day_and_bad_input(self):
        r = self.make(13)
        res = self.move(r, "19:00", date=(self.day + timedelta(days=1)).isoformat())
        self.assertEqual(res.data["local_date"], (self.day + timedelta(days=1)).isoformat())
        self.assertEqual(self.move(r, "").status_code, 400)
