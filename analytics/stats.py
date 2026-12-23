"""Counting the daily totals (``BranchDayStats`` / ``ItemDayStats``).

Celery calls ``refresh`` every hour for the last few days and every night for
the last five weeks (``analytics.tasks``); ``manage.py analytics_backfill``
counts further back. Every day of the range gets a row, even with no orders,
so a reader can tell "nothing sold" from "not counted yet".
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction
from django.db.models import Count, F, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from analytics.models import BranchDayStats, ItemDayStats
from core.utils.timezones import branch_zone_name
from orders.models import Order, OrderItem, OrderStatus
from tenants.models import Branch

# Days this close to today are always counted from orders (see services.Scope).
LIVE_DAYS = 2


def zone_name(branch: Branch) -> str:
    """The time zone the branch's days are counted in: its own, or the
    platform's when it has none (the same rule as for bookings)."""
    return branch_zone_name(branch)


def local_today(tz) -> date:
    return timezone.now().astimezone(tz).date()


def day_start(day: date, tz) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz)


def refresh(branch: Branch, first: date, last: date) -> int:
    """Count ``first``..``last`` (both included, the branch's own days) again.
    Returns the number of days written."""
    if first > last:
        return 0
    name = zone_name(branch)
    tz = ZoneInfo(name)
    start, end = day_start(first, tz), day_start(last + timedelta(days=1), tz)
    orders = Order.objects.filter(branch=branch, created_at__gte=start, created_at__lt=end)

    by_day: dict[date, dict] = defaultdict(lambda: {"revenue": Decimal("0"), "orders": 0, "status": {}})
    for row in (
        orders.annotate(day=TruncDate("created_at", tzinfo=tz))
        .values("day", "status").annotate(n=Count("id"), money=Sum(F("total") - F("refunded_amount"))).order_by()
    ):
        entry = by_day[row["day"]]
        entry["status"][row["status"]] = row["n"]
        if row["status"] != OrderStatus.CANCELLED:
            entry["orders"] += row["n"]
            entry["revenue"] += row["money"] or Decimal("0")

    items = [
        ItemDayStats(branch=branch, day=row["day"], menu_item_id=row["menu_item"],
                     quantity=row["qty"] or 0, revenue=row["money"] or Decimal("0"))
        for row in (
            OrderItem.objects.filter(order__in=orders.exclude(status=OrderStatus.CANCELLED))
            .annotate(day=TruncDate("order__created_at", tzinfo=tz))
            .values("day", "menu_item").annotate(qty=Sum("quantity"), money=Sum("total_price")).order_by()
        )
    ]

    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    with transaction.atomic():
        BranchDayStats.objects.filter(branch=branch, day__gte=first, day__lte=last).delete()
        BranchDayStats.objects.bulk_create([
            BranchDayStats(branch=branch, day=d, time_zone=name, revenue=by_day[d]["revenue"] if d in by_day else 0,
                           orders=by_day[d]["orders"] if d in by_day else 0,
                           status_counts=by_day[d]["status"] if d in by_day else {})
            for d in days
        ])
        ItemDayStats.objects.filter(branch=branch, day__gte=first, day__lte=last).delete()
        ItemDayStats.objects.bulk_create(items, batch_size=500)
    return len(days)


def refresh_all(*, days_back: int, until_days_back: int = 1) -> int:
    """Count, for every branch, from ``days_back`` to ``until_days_back`` days
    before its own today. Returns the number of branches done."""
    done = 0
    for branch in Branch.objects.all().only("id", "time_zone").iterator():
        today = local_today(ZoneInfo(zone_name(branch)))
        refresh(branch, today - timedelta(days=days_back), today - timedelta(days=until_days_back))
        done += 1
    return done
