"""GET /api/superadmin/stats/ — live numbers for the platform dashboard."""
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from orders.models import Order, OrderStatus
from orders.tests.test_console_pending_order_count import make_branch, make_order, make_tenant_with_owner, make_user
from reservations.models import Reservation, ReservationStatus

URL = "/api/superadmin/stats/"


class PlatformStatsTests(TestCase):
    def setUp(self):
        self.root = make_user(is_superuser=True, is_staff=True)
        _, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, currency="IRT")

    def get(self, user=None):
        client = APIClient()
        client.force_authenticate(user or self.root)
        return client.get(URL)

    def test_superuser_only(self):
        self.assertEqual(self.get(make_user()).status_code, 403)
        self.assertEqual(APIClient().get(URL).status_code, 401)

    @override_settings(EMAIL_HOST="")
    def test_counts_today_and_revenue_per_currency(self):
        make_order(self.branch, total=Decimal("100000"), currency="IRT")
        make_order(self.branch, total=Decimal("50000"), currency="")  # falls back to the branch currency
        make_order(self.branch, total=Decimal("999"), currency="IRT", status=OrderStatus.CANCELLED)  # not revenue
        old = make_order(self.branch, total=Decimal("1"), currency="IRT")
        Order.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=2))
        Reservation.objects.create(
            branch=self.branch, guest_name="N", guest_phone="1", party_size=2,
            reserved_at=timezone.now() + timedelta(minutes=5), status=ReservationStatus.CONFIRMED,
        )

        with mock.patch("notifications.push.is_configured", return_value=True):
            data = self.get().data

        self.assertEqual(data["orders_today"], 2)
        self.assertEqual(data["revenue_today"], [{"currency": "IRT", "amount": "150000.00"}])
        self.assertEqual(data["active_businesses"], 1)
        self.assertEqual(data["top_businesses_7d"][0], {"name": self.tenant.name, "orders": 3})
        self.assertEqual(data["delivery"], {"push": True, "email": False, "sms": False})
        self.assertIn("reservations_today", data)
        self.assertIn("failed_topups_today", data)
