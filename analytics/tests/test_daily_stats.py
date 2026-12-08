"""Console analytics read daily totals counted ahead of time by Celery."""
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.test import SimpleTestCase

from analytics import stats, tasks
from analytics.models import BranchDayStats, ItemDayStats
from analytics.services import scope_for
from analytics.tests.test_analytics import AnalyticsTests
from orders.models import OrderStatus
from tenants.models import Branch


class AnalyticsFromDailyTotalsTests(AnalyticsTests):
    """Every answer of AnalyticsTests again, with the daily totals counted:
    the numbers must not change."""

    def setUp(self):
        super().setUp()
        Branch.objects.filter(pk=self.other.pk).update(time_zone="Asia/Tehran")
        self.other.refresh_from_db()
        stats.refresh_all(days_back=100)

    def test_old_days_come_from_the_totals(self):
        scope = scope_for(user=self.owner, tenant_id=self.tenant.id)
        days, live = scope.split(scope.start, scope.end)
        today = stats.local_today(ZoneInfo("Asia/Tehran"))
        self.assertEqual(days[1], today - timedelta(days=2))
        self.assertEqual(len(live), 2)  # the first part-day, and yesterday + today
        # Change a stored total: the answer follows it (it was not counted from orders).
        row = BranchDayStats.objects.get(branch=self.branch, day=(self.now - timedelta(days=3)).astimezone(scope.tz).date())
        BranchDayStats.objects.filter(pk=row.pk).update(revenue=row.revenue + 1000)
        self.assertEqual(self.get("summary/").json()["totalRevenue"], 1390.0)

    def test_missing_day_means_counting_from_orders(self):
        day = stats.local_today(ZoneInfo("Asia/Tehran")) - timedelta(days=10)
        BranchDayStats.objects.filter(branch=self.branch, day=day).delete()
        scope = scope_for(user=self.owner, tenant_id=self.tenant.id)
        days, live = scope.split(scope.start, scope.end)
        self.assertIsNone(days)
        self.assertEqual(live, [(scope.start, scope.end)])
        self.assertEqual(self.get("summary/").json()["totalRevenue"], 390.0)

    def test_branch_in_another_time_zone_means_counting_from_orders(self):
        Branch.objects.filter(pk=self.other.pk).update(time_zone="Europe/Berlin")
        scope = scope_for(user=self.owner, tenant_id=self.tenant.id)
        self.assertIsNone(scope.split(scope.start, scope.end)[0])

    def test_what_a_day_holds(self):
        day = (self.now - timedelta(days=2)).astimezone(ZoneInfo("Asia/Tehran")).date()
        row = BranchDayStats.objects.get(branch=self.branch, day=day)
        self.assertEqual((row.revenue, row.orders, row.time_zone), (Decimal("0"), 0, "Asia/Tehran"))
        self.assertEqual(row.status_counts, {OrderStatus.CANCELLED: 1})  # counted by status, not in revenue
        self.assertFalse(ItemDayStats.objects.filter(branch=self.branch, day=day).exists())
        tea = ItemDayStats.objects.get(menu_item=self.tea, day=(self.now - timedelta(days=3)).astimezone(ZoneInfo("Asia/Tehran")).date())
        self.assertEqual((tea.quantity, tea.revenue), (4, Decimal("80")))

    def test_tasks_count_again(self):
        BranchDayStats.objects.all().delete()
        self.assertEqual(tasks.refresh_recent_stats(), {"branches": 2})
        self.assertEqual(BranchDayStats.objects.filter(branch=self.branch).count(), 4)
        self.assertEqual(tasks.refresh_month_stats(), {"branches": 2})
        self.assertEqual(BranchDayStats.objects.filter(branch=self.branch).count(), 35)


class QueueRoutingTests(SimpleTestCase):
    def test_slow_jobs_go_to_the_heavy_queue(self):
        from SmartRestaurant.celery import app

        router = app.amqp.router
        queue = lambda name: router.route({}, name)["queue"].name  # noqa: E731
        self.assertEqual(queue("uploads.tasks.process_upload_asset"), settings.HEAVY_QUEUE)
        self.assertEqual(queue("analytics.tasks.refresh_month_stats"), settings.HEAVY_QUEUE)
        self.assertEqual(queue("notifications.tasks.send_push"), "celery")
        self.assertEqual(queue("accounts.tasks.send_code_email_task"), "celery")
