"""Reservation reminders, past reservations, unaccepted orders, push and email."""
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from notifications.models import Notification, NotificationPreference, PushDevice
from orders.models import Order, OrderStatus
from orders.services.automation import handle_unaccepted
from orders.tests.test_console_pending_order_count import (
    make_branch,
    make_order,
    make_tenant_with_owner,
    make_user,
)
from reservations.models import BranchReservationRules, Reservation, ReservationStatus
from reservations.services.automation import close_past, send_reminders


def make_reservation(branch, *, customer, starts_in, created_ago=timedelta(days=1), status=ReservationStatus.CONFIRMED, minutes=60):
    now = timezone.now()
    r = Reservation.objects.create(
        branch=branch, customer=customer, guest_name="Nima", guest_phone="0912",
        party_size=2, reserved_at=now + starts_in, duration_minutes=minutes, status=status,
    )
    Reservation.objects.filter(pk=r.pk).update(created_at=now - created_ago)
    r.refresh_from_db()
    return r


def kinds(user):
    return list(Notification.objects.filter(recipient=user).values_list("type", flat=True))


class ReservationReminderTests(TestCase):
    def setUp(self):
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, reservations_enabled=True)
        self.guest = make_user()

    def run_jobs(self):
        with self.captureOnCommitCallbacks(execute=True):
            return send_reminders()

    def test_reminded_once_inside_the_hour(self):
        r = make_reservation(self.branch, customer=self.guest, starts_in=timedelta(minutes=50))
        self.assertEqual(self.run_jobs()["sent"], 1)
        self.assertEqual(self.run_jobs()["sent"], 0)  # never twice
        self.assertEqual(kinds(self.guest), ["reservation_reminder"])
        r.refresh_from_db()
        self.assertIsNotNone(r.reminder_sent_at)

    def test_not_yet_and_cancelled_are_left_alone(self):
        make_reservation(self.branch, customer=self.guest, starts_in=timedelta(hours=3))
        make_reservation(self.branch, customer=self.guest, starts_in=timedelta(minutes=30), status=ReservationStatus.CANCELLED)
        self.assertEqual(self.run_jobs(), {"sent": 0, "skipped": 0})
        self.assertEqual(kinds(self.guest), [])

    def test_booked_inside_the_window_gets_no_reminder(self):
        make_reservation(self.branch, customer=self.guest, starts_in=timedelta(minutes=40), created_ago=timedelta(minutes=5))
        self.assertEqual(self.run_jobs(), {"sent": 0, "skipped": 1})
        self.assertEqual(kinds(self.guest), [])

    def test_branch_lead_time_and_off_switch(self):
        BranchReservationRules.objects.create(branch=self.branch, reminder_minutes=180)
        make_reservation(self.branch, customer=self.guest, starts_in=timedelta(hours=2))
        self.assertEqual(self.run_jobs()["sent"], 1)
        BranchReservationRules.objects.filter(branch=self.branch).update(reminder_minutes=0)
        make_reservation(self.branch, customer=self.guest, starts_in=timedelta(minutes=10))
        self.assertEqual(self.run_jobs()["sent"], 0)


class PastReservationTests(TestCase):
    def setUp(self):
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, reservations_enabled=True)
        self.guest = make_user()

    def test_statuses_after_the_time_passes(self):
        late = make_reservation(self.branch, customer=self.guest, starts_in=-timedelta(minutes=40))
        early = make_reservation(self.branch, customer=self.guest, starts_in=-timedelta(minutes=10))
        seated = make_reservation(self.branch, customer=self.guest, starts_in=-timedelta(hours=2), status=ReservationStatus.SEATED)
        still_seated = make_reservation(self.branch, customer=self.guest, starts_in=-timedelta(minutes=30), status=ReservationStatus.SEATED)
        unanswered = make_reservation(self.branch, customer=self.guest, starts_in=-timedelta(minutes=1), status=ReservationStatus.PENDING)
        with self.captureOnCommitCallbacks(execute=True):
            counts = close_past()
        self.assertEqual(counts, {"no_show": 1, "completed": 1, "cancelled": 1, "waitlist_expired": 0})
        for obj, expected in (
            (late, "no_show"), (early, "confirmed"), (seated, "completed"),
            (still_seated, "seated"), (unanswered, "cancelled"),
        ):
            obj.refresh_from_db()
            self.assertEqual(obj.status, expected)
        self.assertEqual(kinds(self.guest), ["reservation_cancelled"])  # only the unanswered one is told


class UnacceptedOrderTests(TestCase):
    def setUp(self):
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant)
        self.customer = make_user()

    def order(self, minutes_ago):
        o = make_order(self.branch, customer=self.customer)
        Order.objects.filter(pk=o.pk).update(created_at=timezone.now() - timedelta(minutes=minutes_ago))
        return o

    def run_job(self):
        with self.captureOnCommitCallbacks(execute=True):
            return handle_unaccepted()

    def test_warns_once_then_cancels_with_refund(self):
        o = self.order(12)
        self.assertEqual(self.run_job(), {"warned": 1, "cancelled": 0})
        self.assertEqual(self.run_job(), {"warned": 0, "cancelled": 0})
        self.assertEqual(kinds(self.owner), ["order_pending_warning"])

        Order.objects.filter(pk=o.pk).update(created_at=timezone.now() - timedelta(minutes=31))
        with mock.patch("orders.services.payments.refund_cancelled") as refund:
            self.assertEqual(self.run_job(), {"warned": 0, "cancelled": 1})
        refund.assert_called_once()
        o.refresh_from_db()
        self.assertEqual(o.status, OrderStatus.CANCELLED)
        self.assertIn("order_auto_cancelled", kinds(self.owner))
        self.assertEqual(kinds(self.customer), ["order_auto_cancelled_customer"])

    def test_branch_settings_and_accepted_orders(self):
        self.branch.order_warn_minutes = 0
        self.branch.order_auto_cancel_minutes = 0
        self.branch.save(update_fields=["order_warn_minutes", "order_auto_cancel_minutes"])
        self.order(120)
        self.assertEqual(self.run_job(), {"warned": 0, "cancelled": 0})

        self.branch.order_auto_cancel_minutes = 30
        self.branch.save(update_fields=["order_auto_cancel_minutes"])
        accepted = self.order(120)
        Order.objects.filter(pk=accepted.pk).update(status=OrderStatus.CONFIRMED)
        self.assertEqual(self.run_job()["cancelled"], 1)  # only the pending one
        accepted.refresh_from_db()
        self.assertEqual(accepted.status, OrderStatus.CONFIRMED)

    def test_no_warning_when_cancel_comes_first(self):
        self.branch.order_warn_minutes = 30
        self.branch.order_auto_cancel_minutes = 15
        self.branch.save(update_fields=["order_warn_minutes", "order_auto_cancel_minutes"])
        self.order(20)
        with mock.patch("wallet.services.refund_order"):
            self.assertEqual(self.run_job(), {"warned": 0, "cancelled": 1})


class PushDeviceApiTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.url = "/api/notifications/register-device/"

    def test_register_moves_token_and_unregister(self):
        other = make_user()
        PushDevice.objects.create(user=other, token="tok-1")
        res = self.client.post(self.url, {"token": "tok-1", "platform": "web"}, format="json", HTTP_ACCEPT_LANGUAGE="en")
        self.assertEqual(res.status_code, 201, res.data)
        device = PushDevice.objects.get(token="tok-1")
        self.assertEqual((device.user_id, device.language), (self.user.id, "en"))

        self.assertEqual(self.client.post(self.url, {"token": ""}, format="json").status_code, 400)
        self.assertEqual(self.client.post(self.url, {"token": "x", "platform": "fax"}, format="json").status_code, 400)

        self.assertEqual(self.client.delete(self.url, {"token": "tok-1"}, format="json").status_code, 204)
        self.assertFalse(PushDevice.objects.filter(token="tok-1").exists())

    def test_requires_sign_in(self):
        self.assertEqual(APIClient().post(self.url, {"token": "t"}, format="json").status_code, 401)


FAKE_ACCOUNT = '{"client_email": "x@y.iam.gserviceaccount.com", "private_key": "k", "project_id": "samoon-test"}'


class PushAndEmailDeliveryTests(TestCase):
    def setUp(self):
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant)
        self.customer = make_user(email="guest@example.com")
        PushDevice.objects.create(user=self.customer, token="tok-fa", language="fa")
        PushDevice.objects.create(user=self.customer, token="tok-en", language="en")

    def notify_status(self):
        from notifications import events

        order = make_order(self.branch, customer=self.customer, status=OrderStatus.READY)
        with self.captureOnCommitCallbacks(execute=True):
            events.order_status_changed(order)

    @mock.patch.dict("os.environ", {"FCM_SERVICE_ACCOUNT_JSON": FAKE_ACCOUNT})
    def test_push_goes_to_every_device_in_its_language(self):
        with mock.patch("notifications.push._access_token", return_value="at"), \
                mock.patch("notifications.push._post_json", return_value=(200, {"name": "m1"})) as post:
            self.notify_status()
        self.assertEqual(post.call_count, 2)
        sent = {c.args[1]["message"]["token"]: c.args[1]["message"]["data"] for c in post.call_args_list}
        self.assertEqual(sent["tok-en"]["title"], "Order update")
        self.assertEqual(sent["tok-fa"]["title"], "وضعیت سفارش")
        self.assertTrue(sent["tok-en"]["url"].endswith(f"/track"))
        self.assertTrue(post.call_args_list[0].args[0].endswith("/projects/samoon-test/messages:send"))

    @mock.patch.dict("os.environ", {"FCM_SERVICE_ACCOUNT_JSON": FAKE_ACCOUNT})
    def test_dead_token_is_removed_and_pref_off_sends_nothing(self):
        gone = (404, {"error": {"status": "NOT_FOUND", "details": [{"errorCode": "UNREGISTERED"}]}})
        with mock.patch("notifications.push._access_token", return_value="at"), \
                mock.patch("notifications.push._post_json", return_value=gone):
            self.notify_status()
        self.assertFalse(PushDevice.objects.filter(user=self.customer).exists())

        PushDevice.objects.create(user=self.customer, token="tok-new")
        NotificationPreference.objects.create(user=self.customer, tenant=None, category="order", channels={"push": False})
        with mock.patch("notifications.push._post_json") as post:
            self.notify_status()
        post.assert_not_called()

    def test_no_firebase_key_means_no_push(self):
        with mock.patch("notifications.push._post_json") as post:
            self.notify_status()
        post.assert_not_called()
        self.assertEqual(kinds(self.customer), ["order_status_changed"])  # in-app still stored

    @override_settings(EMAIL_HOST="smtp.example.com", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_email_for_money_events_only(self):
        from notifications.delivery import deliver_email
        from notifications.services import _create

        refund = _create(recipients=[self.customer], type_="wallet_refund",
                         data={"amount": "10", "currency": "IRT"}, link_href="/dashboard/wallet")[0]
        # Creating it queued the email (Celery runs eagerly in tests): exactly one.
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(deliver_email(refund.id))  # and the sender works on its own
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[0].to, ["guest@example.com"])
        self.assertIn("/dashboard/wallet", mail.outbox[0].body)

        from notifications.delivery import channels_for
        self.assertIn("email", channels_for(refund))
        status = _create(recipients=[self.customer], type_="order_status_changed", data={"status": "ready"})[0]
        self.assertNotIn("email", channels_for(status))

    def test_no_smtp_means_no_email(self):
        from notifications.delivery import deliver_email
        from notifications.services import _create

        refund = _create(recipients=[self.customer], type_="wallet_refund", data={})[0]
        self.assertFalse(deliver_email(refund.id))
        self.assertEqual(len(mail.outbox), 0)
