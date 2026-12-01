"""Email codes: emailed when SMTP is set up, otherwise kept for the admin."""
from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import OTPCode
from orders.tests.test_console_pending_order_count import make_user

URL = "/api/auth/verify-email/request/"


class EmailCodeDeliveryTests(TestCase):
    def request_code(self, email="new@example.com"):
        user = make_user(email="")
        client = APIClient()
        client.force_authenticate(user)
        return client.post(URL, {"email": email}, format="json")

    @override_settings(EMAIL_HOST="")
    def test_without_email_service_the_code_waits_in_admin(self):
        res = self.request_code()
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["delivery"], "admin")
        self.assertEqual(len(mail.outbox), 0)
        otp = OTPCode.objects.get(identifier="new@example.com")  # what Django admin -> OTP codes shows
        self.assertGreater((otp.expires_at - timezone.now()).total_seconds(), 9 * 60)  # 10 minutes, not 2

    @override_settings(EMAIL_HOST="smtp.example.com", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_with_smtp_the_code_is_emailed(self):
        res = self.request_code()
        self.assertEqual(res.data["delivery"], "email")
        self.assertEqual(len(mail.outbox), 1)
        otp = OTPCode.objects.get(identifier="new@example.com")
        self.assertEqual(mail.outbox[0].to, ["new@example.com"])
        self.assertIn(otp.code, mail.outbox[0].body)

    @override_settings(EMAIL_HOST="smtp.example.com", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_phone_codes_are_never_emailed(self):
        client = APIClient()
        res = client.post("/api/auth/send-otp/", {"country_code": "+98", "phone_number": "9121234567"}, format="json")
        self.assertEqual(res.status_code, 204)
        self.assertEqual(len(mail.outbox), 0)
