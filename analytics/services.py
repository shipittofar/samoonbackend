"""Numbers for the console analytics page, worked out from orders and reservations.

Scope: a business (all branches the user may see analytics for) or one branch.
Period: ``date_from``..``date_to`` (default: the last 30 days); every figure is
compared with the period of the same length just before it.

Money is in the branches' menu currency (``currency`` in every answer), from
orders that were not cancelled, less what was refunded. It adds up orders,
paid or not; ``summary``'s ``money`` is what was really received and given
back, by when that happened. Days are counted in the branch's time zone.

Order numbers for whole days at least two days old come from the daily totals
Celery keeps (``analytics.stats``); the rest of the period is counted from
orders. When the totals are missing for any of those days (not counted yet,
or a branch changed time zone) the whole period is counted from orders.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count, F, Min, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from access.authorization.console_workspace import user_has_console_permissions, user_is_tenant_owner
from analytics import stats
from analytics.models import BranchDayStats, ItemDayStats
from core.utils.timezones import branch_zone_name, business_zone
from menu.models import MenuItem
from orders.models import (
    Order,
    OrderItem,
    OrderPayment,
    OrderRefund,
    OrderRefundPart,
    OrderStatus,
    PaymentStatus,
    RefundReason,
)
from orders.services.refunds_due import DUE_AMOUNT, REFUND_DUE
from reservations.models import Reservation
from reservations.models.reservation import ReservationStatus
from tenants.models import Branch, Tenant

PERMISSION = "analytics.view"
DEFAULT_DAYS = 30
MAX_SERIES_DAYS = 92
TOP = 5
ACTIVE_RESERVATION = (ReservationStatus.PENDING, ReservationStatus.CONFIRMED)


# ── scope and period ──────────────────────────────────────────────────────────

class Scope:
    def __init__(self, tenant: Tenant, branches: list[Branch], start: datetime, end: datetime):
        self.tenant = tenant
        self.branches = branches
        self.start = start
        self.end = end
        self.prev_start = start - (end - start)
        # The first branch's zone (or the platform's) — the zone daily stats use.
        self.tz = ZoneInfo(branch_zone_name(branches[0])) if branches else business_zone()

    @property
    def currency(self) -> str:
        return next((b.currency for b in self.branches if b.currency), "IRT")

    def orders(self, start=None, end=None):
        return Order.objects.filter(
            branch__in=self.branches,
            created_at__gte=start or self.start,
            created_at__lt=end or self.end,
        ).exclude(status=OrderStatus.CANCELLED)

    def reservations(self, start=None, end=None):
        return Reservation.objects.filter(
            branch__in=self.branches,
            reserved_at__gte=start or self.start,
            reserved_at__lt=end or self.end,
        )

    def split(self, start: datetime, end: datetime):
        """Part of ``start``..``end`` the daily totals can answer, and the rest.

        Returns ``(first_day, last_day)`` (both included, or None) and the
        ``[(from, to)]`` moments still to count from orders."""
        if any(stats.zone_name(b) != self.tz.key for b in self.branches):
            return None, [(start, end)]
        local_start = start.astimezone(self.tz)
        first = local_start.date() + timedelta(days=0 if local_start.time() == time.min else 1)
        last = min(end.astimezone(self.tz).date(), stats.local_today(self.tz) - timedelta(days=stats.LIVE_DAYS - 1)) - timedelta(days=1)
        if first > last:
            return None, [(start, end)]
        wanted = len(self.branches) * ((last - first).days + 1)
        have = BranchDayStats.objects.filter(
            branch__in=self.branches, day__gte=first, day__lte=last, time_zone=self.tz.key
        ).count()
        if have != wanted:
            return None, [(start, end)]
        a, b = stats.day_start(first, self.tz), stats.day_start(last + timedelta(days=1), self.tz)
        return (first, last), [(x, y) for x, y in ((start, a), (b, end)) if x < y]

    def day_rows(self, days):
        return BranchDayStats.objects.filter(branch__in=self.branches, day__gte=days[0], day__lte=days[1])

    def days(self) -> list[date]:
        last = (self.end - timedelta(microseconds=1)).astimezone(self.tz).date()
        first = max(self.start.astimezone(self.tz).date(), last - timedelta(days=MAX_SERIES_DAYS - 1))
        return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def _parse_moment(value: str | None, *, end: bool) -> datetime | None:
    if not value:
        return None
    moment = parse_datetime(value)
    if moment is None:
        day = parse_date(value)
        if day is None:
            raise ValidationError({"date": f"Not a date: {value}"})
        moment = datetime.combine(day + timedelta(days=1) if end else day, time.min)
    if timezone.is_naive(moment):
        moment = timezone.make_aware(moment, timezone.get_default_timezone())
    return moment


def _branches_for(user, tenant: Tenant, branch_id=None) -> list[Branch]:
    branches = Branch.objects.filter(tenant=tenant).order_by("created_at")
    if branch_id:
        branches = branches.filter(id=branch_id)
        if not branches.exists():
            raise NotFound("Branch not found.")
    if user_is_tenant_owner(user=user, tenant_id=tenant.id):
        return list(branches)
    allowed = [
        b for b in branches
        if user_has_console_permissions(user=user, tenant_id=tenant.id, branch_id=b.id, permission_slugs=(PERMISSION,))
    ]
    if not allowed:
        raise PermissionDenied("You cannot see analytics for this business.")
    return allowed


def scope_for(*, user, tenant_id, branch_id=None, date_from=None, date_to=None) -> Scope:
    if not tenant_id:
        raise ValidationError({"tenantId": "Required."})
    try:
        tenant = Tenant.objects.filter(pk=tenant_id).first()
    except (ValueError, TypeError, DjangoValidationError):  # not a UUID
        tenant = None
    if tenant is None:
        raise NotFound("Business not found.")
    branches = _branches_for(user, tenant, branch_id)
    end = _parse_moment(date_to, end=True) or timezone.now()
    start = _parse_moment(date_from, end=False) or end - timedelta(days=DEFAULT_DAYS)
    if start >= end:
        raise ValidationError({"dateFrom": "Must be before dateTo."})
    return Scope(tenant, branches, start, end)


# ── helpers ───────────────────────────────────────────────────────────────────

def _money(value) -> float:
    return float(round(Decimal(value or 0), 2))


def _change(current, previous) -> float:
    current, previous = float(current or 0), float(previous or 0)
    if not previous:
        return 0.0
    return round((current - previous) / previous * 100, 1)


def _totals(scope: Scope, start, end) -> tuple[Decimal, int]:
    """Revenue and number of orders (not cancelled) from ``start`` to ``end``."""
    days, live = scope.split(start, end)
    revenue, count = Decimal("0"), 0
    if days:
        agg = scope.day_rows(days).aggregate(revenue=Sum("revenue"), count=Sum("orders"))
        revenue, count = agg["revenue"] or Decimal("0"), agg["count"] or 0
    for a, b in live:
        agg = scope.orders(a, b).aggregate(revenue=Sum(F("total") - F("refunded_amount")), count=Count("id"))
        revenue += agg["revenue"] or Decimal("0")
        count += agg["count"] or 0
    return revenue, count


def _daily_revenue(scope: Scope) -> dict:
    days, live = scope.split(scope.start, scope.end)
    by_day: dict = defaultdict(Decimal)
    if days:
        for row in scope.day_rows(days).values("day").annotate(value=Sum("revenue")).order_by():
            by_day[row["day"]] += row["value"] or Decimal("0")
    for a, b in live:
        for row in (
            scope.orders(a, b).annotate(day=TruncDate("created_at", tzinfo=scope.tz))
            .values("day").annotate(value=Sum(F("total") - F("refunded_amount"))).order_by()
        ):
            by_day[row["day"]] += row["value"] or Decimal("0")
    return by_day


def _status_counts(scope: Scope) -> dict:
    """Orders of the period by status, cancelled included."""
    days, live = scope.split(scope.start, scope.end)
    counts: dict = defaultdict(int)
    if days:
        for row in scope.day_rows(days).values_list("status_counts", flat=True):
            for status, n in (row or {}).items():
                counts[status] += n
    for a, b in live:
        for status, n in (
            Order.objects.filter(branch__in=scope.branches, created_at__gte=a, created_at__lt=b)
            .values_list("status").annotate(n=Count("id")).values_list("status", "n").order_by()
        ):
            counts[status] += n
    return dict(counts)


def _series(scope: Scope, rows) -> list[dict]:
    by_day = rows if isinstance(rows, dict) else {row["day"]: row["value"] for row in rows}
    return [{"date": d.isoformat(), "value": float(round(Decimal(by_day.get(d) or 0), 2))} for d in scope.days()]


def _new_customers(scope: Scope, start, end) -> int:
    firsts = (
        Order.objects.filter(branch__in=scope.branches, customer__isnull=False)
        .exclude(status=OrderStatus.CANCELLED)
        .values("customer")
        .annotate(first=Min("created_at"))
        .filter(first__gte=start, first__lt=end)
    )
    return firsts.count()


ITEM_FIELDS = ("menu_item", "menu_item__name", "menu_item__category__name")


def _item_rows(scope: Scope, start, end) -> dict:
    """Per menu item: quantity sold and revenue from ``start`` to ``end``."""
    days, live = scope.split(start, end)
    parts = []
    if days:
        parts.append(
            ItemDayStats.objects.filter(branch__in=scope.branches, day__gte=days[0], day__lte=days[1])
            .values(*ITEM_FIELDS).annotate(qty=Sum("quantity"), revenue=Sum("revenue")).order_by()
        )
    for a, b in live:
        parts.append(
            OrderItem.objects.filter(order__in=scope.orders(a, b))
            .values(*ITEM_FIELDS).annotate(qty=Sum("quantity"), revenue=Sum("total_price")).order_by()
        )
    rows: dict = {}
    for part in parts:
        for row in part:
            seen = rows.get(row["menu_item"])
            if seen is None:
                rows[row["menu_item"]] = dict(row)
            else:
                seen["qty"] = (seen["qty"] or 0) + (row["qty"] or 0)
                seen["revenue"] = (seen["revenue"] or Decimal("0")) + (row["revenue"] or Decimal("0"))
    return rows


# ── answers ───────────────────────────────────────────────────────────────────

HANDED_OVER = (OrderStatus.SERVED, OrderStatus.DELIVERED, OrderStatus.PICKED_UP, OrderStatus.COMPLETED)


def money_received(scope: Scope) -> dict:
    """Received and given back in the period, by the moment of each; and what
    was handed over in the period but is not paid."""
    payments = OrderPayment.objects.filter(
        order__branch__in=scope.branches, paid_at__gte=scope.start, paid_at__lt=scope.end
    ).exclude(refund_parts__refund__reason=RefundReason.ENTRY_MISTAKE)
    refunds = OrderRefund.objects.filter(
        order__branch__in=scope.branches, refunded_at__gte=scope.start, refunded_at__lt=scope.end
    ).exclude(reason=RefundReason.ENTRY_MISTAKE)
    by_method: dict = defaultdict(lambda: {"collected": Decimal("0"), "refunded": Decimal("0")})
    for row in payments.order_by().values("method").annotate(value=Sum("amount")):
        by_method[row["method"]]["collected"] += row["value"]
    parts = OrderRefundPart.objects.filter(refund__in=refunds)
    for row in parts.order_by().values("method").annotate(value=Sum("amount")):
        by_method[row["method"]]["refunded"] += row["value"]
    unpaid = scope.orders().filter(status__in=HANDED_OVER, payment_status=PaymentStatus.PENDING, total__gt=0).aggregate(
        value=Sum(F("total") - F("paid_amount")), count=Count("id")
    )
    due = Order.objects.filter(
        REFUND_DUE, branch__in=scope.branches, created_at__gte=scope.start, created_at__lt=scope.end
    ).aggregate(value=Sum(DUE_AMOUNT), count=Count("id"))
    return {
        "collected": _money(sum((m["collected"] for m in by_method.values()), Decimal("0"))),
        "refunded": _money(sum((m["refunded"] for m in by_method.values()), Decimal("0"))),
        "byMethod": [
            {"method": method, "collected": _money(m["collected"]), "refunded": _money(m["refunded"])}
            for method, m in sorted(by_method.items())
        ],
        "outstanding": _money(unpaid["value"]),
        "outstandingOrders": unpaid["count"],
        # Received for orders of the period that were cancelled, and still to go
        # back: part of "collected", in neither the revenue nor "refunded".
        "refundDue": _money(due["value"]),
        "refundDueOrders": due["count"],
        "hasEstimated": payments.filter(estimated=True).exists() or refunds.filter(estimated=True).exists(),
    }


def summary(scope: Scope) -> dict:
    revenue, count = _totals(scope, scope.start, scope.end)
    prev_revenue, prev_count = _totals(scope, scope.prev_start, scope.start)
    reservations = scope.reservations().exclude(status=ReservationStatus.CANCELLED).count()
    prev_reservations = scope.reservations(scope.prev_start, scope.start).exclude(status=ReservationStatus.CANCELLED).count()
    customers = _new_customers(scope, scope.start, scope.end)
    prev_customers = _new_customers(scope, scope.prev_start, scope.start)
    return {
        "currency": scope.currency,
        "periodDays": max(1, round((scope.end - scope.start).total_seconds() / 86400)),
        "totalRevenue": _money(revenue),
        "revenueChangePct": _change(revenue, prev_revenue),
        "totalOrders": count,
        "ordersChangePct": _change(count, prev_count),
        "totalReservations": reservations,
        "reservationsChangePct": _change(reservations, prev_reservations),
        "newCustomers": customers,
        "customersChangePct": _change(customers, prev_customers),
        "money": money_received(scope),
        # Parked features (no backend yet).
        "activeVendors": 0,
        "loyaltyMembersActive": 0,
        "activePromotions": 0,
    }


def revenue(scope: Scope) -> dict:
    total, count = _totals(scope, scope.start, scope.end)
    prev_total, _ = _totals(scope, scope.prev_start, scope.start)
    daily = _daily_revenue(scope)
    items = _item_rows(scope, scope.start, scope.end)
    previous = _item_rows(scope, scope.prev_start, scope.start)
    top = sorted(items.values(), key=lambda r: r["revenue"] or 0, reverse=True)[:TOP]
    return {
        "currency": scope.currency,
        "totalRevenue": _money(total),
        "revenueChangePct": _change(total, prev_total),
        "averageOrderValue": _money(total / count) if count else 0.0,
        "totalOrders": count,
        "dailyRevenue": _series(scope, daily),
        "topItems": [
            {
                "name": r["menu_item__name"],
                "revenue": _money(r["revenue"]),
                "orderCount": r["qty"] or 0,
                "trendPct": _change(r["revenue"], (previous.get(r["menu_item"]) or {}).get("revenue")),
            }
            for r in top
        ],
    }


def reservations(scope: Scope) -> dict:
    now = timezone.now()
    in_period = scope.reservations()
    total = in_period.count()
    prev_total = scope.reservations(scope.prev_start, scope.start).count()
    branches = Reservation.objects.filter(branch__in=scope.branches)
    tables = sum(
        (getattr(getattr(b, "reservation_rules", None), "max_concurrent", None) or 0) for b in scope.branches
    )
    occupied = branches.filter(
        status__in=(ReservationStatus.CONFIRMED, ReservationStatus.SEATED), reserved_at__lte=now, ends_at__gt=now
    ).count()
    daily = (
        in_period.annotate(day=TruncDate("reserved_at", tzinfo=scope.tz))
        .values("day").annotate(value=Count("id")).order_by("day")
    )
    return {
        "totalReservations": total,
        "reservationsChangePct": _change(total, prev_total),
        # Still to come (any date), and what happened in the period.
        "upcomingReservations": branches.filter(status__in=ACTIVE_RESERVATION, reserved_at__gte=now).count(),
        "cancelledReservations": in_period.filter(status__in=(ReservationStatus.CANCELLED, ReservationStatus.NO_SHOW)).count(),
        "completedReservations": in_period.filter(status__in=(ReservationStatus.COMPLETED, ReservationStatus.SEATED)).count(),
        "tablesTotal": tables,
        "tablesOccupied": occupied,
        "occupancyRate": round(occupied / tables * 100) if tables else 0,
        "dailyReservations": _series(scope, daily),
    }


def menu(scope: Scope) -> dict:
    sold = _item_rows(scope, scope.start, scope.end)
    previous = _item_rows(scope, scope.prev_start, scope.start)
    active = list(
        MenuItem.objects.filter(branch__in=scope.branches, is_active=True)
        .values("id", "name", "category__name")
    )

    def perf(item_id, name, category, row):
        qty = (row or {}).get("qty") or 0
        money = (row or {}).get("revenue") or Decimal("0")
        return {
            "itemId": str(item_id),
            "name": name,
            "category": category or "",
            "orderCount": qty,
            "revenue": _money(money),
            "trendPct": _change(money, (previous.get(item_id) or {}).get("revenue")),
            "avgOrderValue": _money(money / qty) if qty else 0.0,
        }

    sold_list = [perf(i, r["menu_item__name"], r["menu_item__category__name"], r) for i, r in sold.items()]
    everything = sold_list + [perf(i["id"], i["name"], i["category__name"], None) for i in active if i["id"] not in sold]
    categories: dict[str, dict] = defaultdict(lambda: {"orderCount": 0, "revenue": 0.0, "itemCount": 0})
    for item in active:
        categories[item["category__name"] or ""]["itemCount"] += 1
    for item in sold_list:
        cat = categories[item["category"]]
        cat["orderCount"] += item["orderCount"]
        cat["revenue"] = round(cat["revenue"] + item["revenue"], 2)
    return {
        "currency": scope.currency,
        "topSellers": sorted(sold_list, key=lambda i: (-i["orderCount"], -i["revenue"]))[:TOP],
        "slowMovers": sorted(everything, key=lambda i: (i["orderCount"], i["revenue"], i["name"]))[:TOP],
        "categoryPerformance": sorted(
            ({"category": name, **values} for name, values in categories.items()),
            key=lambda c: -c["revenue"],
        ),
        "totalItemsSold": sum(i["orderCount"] for i in sold_list),
        "totalMenuRevenue": round(sum(i["revenue"] for i in sold_list), 2),
    }


def branch(scope: Scope) -> dict:
    """One branch: revenue, orders by status (cancelled included) and reservations."""
    branch_id = str(scope.branches[0].id)
    rev = revenue(scope)
    res = reservations(scope)
    by_status = _status_counts(scope)
    period = "month" if round((scope.end - scope.start).days) == DEFAULT_DAYS else f"{(scope.end - scope.start).days}d"
    return {
        "currency": scope.currency,
        "revenue": {
            "branchId": branch_id, "totalRevenue": rev["totalRevenue"], "revenueChangePct": rev["revenueChangePct"],
            "averageOrderValue": rev["averageOrderValue"], "totalOrders": rev["totalOrders"], "period": period,
        },
        "orders": {
            "branchId": branch_id, "totalOrders": sum(by_status.values()), "ordersByStatus": by_status,
            "averageOrderValue": rev["averageOrderValue"], "period": period,
        },
        "reservations": {
            "branchId": branch_id, "totalReservations": res["totalReservations"],
            "upcomingReservations": res["upcomingReservations"], "cancelledReservations": res["cancelledReservations"],
            "occupancyRate": res["occupancyRate"] / 100, "period": period,  # a share (0..1) here
        },
    }
