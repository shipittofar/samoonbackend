"""The live operations board for one branch: what is happening right now.

Open orders (pending to ready), today's reservations still to come or
seated, the waitlist, and a few counts for the branch's day. Everything is
read from the real orders and reservations, on the branch's clock. The
console refetches it when an order, reservation or waitlist event arrives.

Money is left out on purpose: every staff role may open this board, and
sales belong to the analytics pages.

Who: the owner, or staff with operations.view at that branch.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from django.db.models import Count, Prefetch, Q, Sum
from django.utils import timezone

from access.authorization.console_workspace import authorize_console_branch
from core.utils.timezones import branch_zone
from orders.models import Order, OrderStatus, OrderStatusHistory
from orders.services.kitchen import _customer_name, _since
from reservations.models import Reservation, ReservationStatus
from reservations.models.waitlist import WaitlistEntry, WaitlistStatus

LIVE_BOARD_PERMISSIONS = ("operations.view",)
OPEN_STATUSES = (OrderStatus.PENDING, OrderStatus.CONFIRMED, OrderStatus.PREPARING, OrderStatus.READY)
DONE_STATUSES = (OrderStatus.SERVED, OrderStatus.PICKED_UP, OrderStatus.DELIVERED, OrderStatus.COMPLETED)
# An order never closed yesterday should not sit on today's board.
ORDER_WINDOW = timedelta(hours=24)
# When the kitchen gave no estimate.
DEFAULT_PREP_MINUTES = 20
# Food waiting at the pass this long is getting cold.
READY_WAIT_MINUTES = 10
# A booked guest this late has probably not come.
RESERVATION_GRACE = timedelta(minutes=15)
# Shown as "arriving soon".
ARRIVING_SOON = timedelta(minutes=30)
UPCOMING_RESERVATIONS = (ReservationStatus.PENDING, ReservationStatus.CONFIRMED)
WAITING = (WaitlistStatus.WAITING, WaitlistStatus.CALLED)


def _minutes(delta: timedelta) -> int:
    return max(0, int(delta.total_seconds() // 60))


def _day_start(branch, now: datetime) -> tuple:
    zone = branch_zone(branch)
    today = now.astimezone(zone).date()
    return today, datetime.combine(today, time.min, tzinfo=zone)


def _order_row(order: Order, *, now: datetime, warn_minutes: int) -> dict:
    history = sorted(order.status_history.all(), key=lambda h: h.timestamp)
    accepted_at = _since(history, OrderStatus.CONFIRMED) or order.created_at
    status_since = {
        OrderStatus.PENDING: order.created_at,
        OrderStatus.CONFIRMED: accepted_at,
        OrderStatus.PREPARING: _since(history, OrderStatus.PREPARING) or accepted_at,
        OrderStatus.READY: _since(history, OrderStatus.READY) or accepted_at,
    }[order.status]
    if order.status == OrderStatus.PENDING:
        late = _minutes(now - order.created_at) >= warn_minutes
    elif order.status == OrderStatus.READY:
        late = _minutes(now - status_since) >= READY_WAIT_MINUTES
    else:
        late = _minutes(now - accepted_at) >= (order.estimated_time or DEFAULT_PREP_MINUTES)
    table = order.floor_table
    return {
        "id": str(order.id),
        "order_number": order.order_number,
        "status": order.status,
        "order_type": order.order_type,
        "table_number": order.table_number,
        "table_label": (table.name or table.code) if table else "",
        "customer_name": _customer_name(order),
        "item_count": sum(item.quantity for item in order.items.all()),
        "items": [{"name": item.name, "quantity": item.quantity} for item in order.items.all()],
        "payment_status": order.payment_status,
        "estimated_time": order.estimated_time,
        "created_at": order.created_at,
        "accepted_at": accepted_at if order.status != OrderStatus.PENDING else None,
        "status_since": status_since,
        "late": late,
    }


def _reservation_row(reservation: Reservation, *, now: datetime) -> dict:
    upcoming = reservation.status in UPCOMING_RESERVATIONS
    return {
        "id": str(reservation.id),
        "guest_name": reservation.guest_name,
        "party_size": reservation.party_size,
        "reserved_at": reservation.reserved_at,
        "ends_at": reservation.ends_at,
        "status": reservation.status,
        "source": reservation.source,
        "tables": [t.name or t.code for t in reservation.tables.all()],
        "notes": reservation.notes,
        "late": upcoming and reservation.reserved_at + RESERVATION_GRACE <= now,
        "arriving_soon": upcoming and now < reservation.reserved_at + RESERVATION_GRACE
        and reservation.reserved_at <= now + ARRIVING_SOON,
    }


def _avg_prep_minutes(branch, day_start: datetime):
    """Average minutes from accepted to first ready, over today's orders that got there."""
    accepted: dict = {}
    ready: dict = {}
    created: dict = {}
    for h in OrderStatusHistory.objects.filter(
        order__branch=branch,
        order__created_at__gte=day_start,
        status__in=(OrderStatus.CONFIRMED, OrderStatus.READY),
    ).values("order_id", "order__created_at", "status", "timestamp"):
        oid, ts = h["order_id"], h["timestamp"]
        created[oid] = h["order__created_at"]
        if h["status"] == OrderStatus.READY:
            ready[oid] = min(ts, ready.get(oid, ts))
        else:
            accepted[oid] = max(ts, accepted.get(oid, ts))
    spans = [(ready[oid] - accepted.get(oid, created[oid])).total_seconds() / 60 for oid in ready]
    spans = [s for s in spans if s >= 0]
    return round(sum(spans) / len(spans)) if spans else None


def live_board(*, user, tenant_id, branch_id) -> dict:
    branch = authorize_console_branch(
        user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=LIVE_BOARD_PERMISSIONS
    )
    now = timezone.now()
    today, day_start = _day_start(branch, now)
    warn_minutes = getattr(branch, "order_warn_minutes", 0) or 10

    open_orders = (
        Order.objects.filter(branch=branch, status__in=OPEN_STATUSES, created_at__gte=now - ORDER_WINDOW)
        .select_related("customer", "floor_table")
        .prefetch_related(
            "items",
            Prefetch("status_history", queryset=OrderStatusHistory.objects.order_by("timestamp")),
        )
        .order_by("created_at")
    )
    orders = [_order_row(o, now=now, warn_minutes=warn_minutes) for o in open_orders]

    todays = Order.objects.filter(branch=branch, created_at__gte=day_start).aggregate(
        total=Count("id", filter=~Q(status=OrderStatus.CANCELLED)),
        done=Count("id", filter=Q(status__in=DONE_STATUSES)),
        cancelled=Count("id", filter=Q(status=OrderStatus.CANCELLED)),
    )

    day_reservations = Reservation.objects.filter(
        branch=branch, reserved_at__gte=day_start, reserved_at__lt=day_start + timedelta(days=1)
    )
    res_counts = day_reservations.aggregate(
        total=Count("id", filter=~Q(status=ReservationStatus.CANCELLED)),
        guests=Sum("party_size", filter=Q(status__in=UPCOMING_RESERVATIONS)),
        no_show=Count("id", filter=Q(status=ReservationStatus.NO_SHOW)),
    )
    # Seated guests count wherever their booking started (a late dinner may
    # have begun yesterday by the branch's clock, but not 24 hours ago).
    live_reservations = (
        Reservation.objects.filter(branch=branch)
        .filter(
            Q(status=ReservationStatus.SEATED, reserved_at__gte=now - ORDER_WINDOW)
            | Q(pk__in=day_reservations.filter(status__in=UPCOMING_RESERVATIONS).values("pk"))
        )
        .prefetch_related("tables")
        .order_by("reserved_at")
    )
    reservations = [_reservation_row(r, now=now) for r in live_reservations]

    waitlist = WaitlistEntry.objects.filter(branch=branch, day=today, status__in=WAITING).aggregate(
        groups=Count("id"), guests=Sum("party_size")
    )

    return {
        "branch_id": str(branch.id),
        "time_zone": branch_zone(branch).key,
        "server_time": now,
        "day": today.isoformat(),
        "stats": {
            "open_orders": len(orders),
            "pending_orders": sum(1 for o in orders if o["status"] == OrderStatus.PENDING),
            "late_orders": sum(1 for o in orders if o["late"]),
            "orders_today": todays["total"],
            "completed_today": todays["done"],
            "cancelled_today": todays["cancelled"],
            "avg_prep_minutes": _avg_prep_minutes(branch, day_start),
            "reservations_today": res_counts["total"],
            "guests_expected": res_counts["guests"] or 0,
            "seated_now": sum(1 for r in reservations if r["status"] == ReservationStatus.SEATED),
            "no_shows_today": res_counts["no_show"],
            "late_reservations": sum(1 for r in reservations if r["late"]),
            "waitlist_groups": waitlist["groups"],
            "waitlist_guests": waitlist["guests"] or 0,
        },
        "orders": orders,
        "reservations": reservations,
    }
