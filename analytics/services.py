"""Numbers for the console analytics page, worked out from orders and reservations.

Scope: a business (all branches the user may see analytics for) or one branch.
Period: ``date_from``..``date_to`` (default: the last 30 days); every figure is
compared with the period of the same length just before it.

Money is in the branches' menu currency (``currency`` in every answer), from
orders that were not cancelled. Days are counted in the branch's time zone.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Count, Min, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from access.authorization.console_workspace import user_has_console_permissions, user_is_tenant_owner
from menu.models import MenuItem
from orders.models import Order, OrderItem, OrderStatus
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
        try:
            self.tz = ZoneInfo(next((b.time_zone for b in branches if b.time_zone), "UTC"))
        except (ZoneInfoNotFoundError, ValueError):
            self.tz = ZoneInfo("UTC")

    @property
    def currency(self) -> str:
        return next((b.currency for b in self.branches if b.currency), "IRT")

    def orders(self, start=None, end=None):
        return Order.objects.filter(
            branch__in=self.branches,
            created_at__gte=start or self.start,
            created_at__lt=end or self.end,
        ).exclude(status=OrderStatus.CANCELLED)

    def previous_orders(self):
        return self.orders(self.prev_start, self.start)

    def reservations(self, start=None, end=None):
        return Reservation.objects.filter(
            branch__in=self.branches,
            reserved_at__gte=start or self.start,
            reserved_at__lt=end or self.end,
        )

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


def _totals(orders) -> tuple[Decimal, int]:
    agg = orders.aggregate(revenue=Sum("total"), count=Count("id"))
    return agg["revenue"] or Decimal("0"), agg["count"] or 0


def _series(scope: Scope, rows) -> list[dict]:
    by_day = {row["day"]: row["value"] for row in rows}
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


def _item_rows(orders):
    return {
        row["menu_item"]: row
        for row in OrderItem.objects.filter(order__in=orders)
        .values("menu_item", "menu_item__name", "menu_item__category__name")
        .annotate(qty=Sum("quantity"), revenue=Sum("total_price"))
    }


# ── answers ───────────────────────────────────────────────────────────────────

def summary(scope: Scope) -> dict:
    revenue, count = _totals(scope.orders())
    prev_revenue, prev_count = _totals(scope.previous_orders())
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
        # Parked features (no backend yet).
        "activeVendors": 0,
        "loyaltyMembersActive": 0,
        "activePromotions": 0,
    }


def revenue(scope: Scope) -> dict:
    orders = scope.orders()
    total, count = _totals(orders)
    prev_total, _ = _totals(scope.previous_orders())
    daily = (
        orders.annotate(day=TruncDate("created_at", tzinfo=scope.tz))
        .values("day").annotate(value=Sum("total")).order_by("day")
    )
    items = _item_rows(orders)
    previous = _item_rows(scope.previous_orders())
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
    sold = _item_rows(scope.orders())
    previous = _item_rows(scope.previous_orders())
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
    by_status = dict(
        Order.objects.filter(branch__in=scope.branches, created_at__gte=scope.start, created_at__lt=scope.end)
        .values_list("status").annotate(n=Count("id")).values_list("status", "n")
    )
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
