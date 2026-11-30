"""Daily cleanup and the daily wallet health check."""
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from accounts.models import OTPCode
from core.maintenance import cleanup
from notifications.models import Notification, NotificationStatus, PushDevice
from orders.tests.test_console_pending_order_count import make_user


def aged(model, obj, field, days):
    model.objects.filter(pk=obj.pk).update(**{field: timezone.now() - timedelta(days=days)})


class DailyCleanupTests(TestCase):
    def setUp(self):
        self.user = make_user()

    def otp(self, days_old):
        code = OTPCode.objects.create(
            identifier="+989121234567", otp_type="login-signup", code="123456",
            expires_at=timezone.now() + timedelta(minutes=2),
        )
        aged(OTPCode, code, "created_at", days_old)
        return code

    def notification(self, status, days_old):
        n = Notification.objects.create(recipient=self.user, type="password_changed", category="system", status=status)
        aged(Notification, n, "created_at", days_old)
        return n

    def test_old_rows_go_recent_rows_stay(self):
        old_otp, new_otp = self.otp(2), self.otp(0)
        keep = [
            self.notification(NotificationStatus.DELETED, 3),
            self.notification(NotificationStatus.READ, 60),
            self.notification(NotificationStatus.ARCHIVED, 60),
            self.notification(NotificationStatus.UNREAD, 120),
        ]
        gone = [
            self.notification(NotificationStatus.DELETED, 8),
            self.notification(NotificationStatus.READ, 91),
            self.notification(NotificationStatus.ARCHIVED, 91),
            self.notification(NotificationStatus.UNREAD, 181),
        ]
        fresh_device = PushDevice.objects.create(user=self.user, token="fresh")
        stale_device = PushDevice.objects.create(user=self.user, token="stale")
        aged(PushDevice, stale_device, "last_seen_at", 181)

        result = cleanup()

        self.assertEqual(result, {
            "otp_codes": 1, "notifications_deleted": 1, "notifications_read": 2,
            "notifications_unread": 1, "push_devices": 1,
        })
        self.assertFalse(OTPCode.objects.filter(pk=old_otp.pk).exists())
        self.assertTrue(OTPCode.objects.filter(pk=new_otp.pk).exists())
        self.assertEqual(set(Notification.objects.values_list("pk", flat=True)), {n.pk for n in keep})
        self.assertFalse(Notification.objects.filter(pk__in=[n.pk for n in gone]).exists())
        self.assertEqual(list(PushDevice.objects.values_list("token", flat=True)), [fresh_device.token])

    def test_large_tables_are_deleted_in_batches(self):
        for _ in range(5):
            self.otp(3)
        with mock.patch("core.maintenance.BATCH", 2):
            self.assertEqual(cleanup()["otp_codes"], 5)
        self.assertEqual(OTPCode.objects.count(), 0)

    def test_task_runs_cleanup(self):
        from core.tasks import daily_cleanup

        self.otp(2)
        self.assertEqual(daily_cleanup()["otp_codes"], 1)


class WalletHealthTaskTests(TestCase):
    def setUp(self):
        self.root = make_user(is_superuser=True, is_staff=True)
        self.customer = make_user()

    def run_task(self, report):
        from wallet.tasks import check_wallet_health

        with mock.patch("wallet.services.health", return_value=report), \
                self.captureOnCommitCallbacks(execute=True):
            return check_wallet_health()

    def test_healthy_ledger_sends_nothing(self):
        result = self.run_task({"ok": True, "problems": [], "accounts": 3, "transactions": 9})
        self.assertEqual(result, {"ok": True, "problems": 0})
        self.assertFalse(Notification.objects.exists())

    def test_problem_alerts_superusers_only(self):
        report = {"ok": False, "problems": ["transaction X does not balance (1.00)", "account Y is negative"],
                  "accounts": 3, "transactions": 9}
        result = self.run_task(report)
        self.assertEqual(result, {"ok": False, "problems": 2})
        alert = Notification.objects.get()
        self.assertEqual((alert.recipient_id, alert.type, alert.priority), (self.root.id, "wallet_health_problem", "urgent"))
        self.assertEqual(alert.data["count"], 2)
        self.assertIn("does not balance", alert.data["first"])

    def test_real_ledger_check_on_an_empty_ledger_is_healthy(self):
        from wallet.tasks import check_wallet_health

        self.assertEqual(check_wallet_health(), {"ok": True, "problems": 0})
