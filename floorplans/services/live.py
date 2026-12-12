"""What is happening at a branch's tables right now, for the staff's live floor view.

Each table is in one state:

- ``seated``: guests are there: a seated reservation holds it, or a dine-in
  order at it is still open (guests who ordered from its QR code).
- ``due``: a reservation's time has come and its guests are not seated yet
  (``late`` once LATE_AFTER has passed; the no-show job follows later).
- ``reserved``: its next reservation starts within LOOKAHEAD.
- ``free``: nothing of the above; ``next`` says when it is booked later.

The plan's drawing comes from the layout endpoint; this only gives the live
state by table id. The view refetches it on reservation and order events and
every minute, as states also change with the clock.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, time, timedelta

from django.db.models import Prefetch, Q
from django.utils import timezone

from floorplans.models import Table
from orders.models import Order, OrderStatus
from reservations.models import Reservation, ReservationStatus
from reservations.services.slots import ACTIVE_STATUSES, branch_zone
from reservations.services.tables import plan_tables

# A table shows its next reservation this long before it starts.
LOOKAHEAD = timedelta(minutes=60)
# Guests not seated this long after their time are late.
LATE_AFTER = timedelta(minutes=15)
# The view looks this far ahead at least (late evenings run past midnight).
MIN_HORIZON = timedelta(hours=6)
# Seated guests and open orders older than this are left out: forgotten, not
# sitting there (the automatic jobs normally close them long before).
STALE_AFTER = timedelta(hours=12)
OPEN_ORDER_STATUSES = (
    OrderStatus.PENDING,
    OrderStatus.CONFIRMED,
    OrderStatus.PREPARING,
    OrderStatus.READY,
    OrderStatus.SERVED,
)
WAITING = (ReservationStatus.PENDING, ReservationStatus.CONFIRMED)


def _summary(r: Reservation, *, now: datetime, zone) -> dict:
    tables = sorted(r.tables.all(), key=lambda t: t.code.lower())
    return {
        "id": r.id,
        "guest_name": r.guest_name,
        "guest_phone": r.guest_phone,
        "party_size": r.party_size,
        "status": r.status,
        "source": r.source,
        "notes": r.notes,
        "date": r.reserved_at.astimezone(zone).date().isoformat(),
        "time": r.reserved_at.astimezone(zone).strftime("%H:%M"),
        "ends": r.ends_at.astimezone(zone).strftime("%H:%M"),
        "starts_at": r.reserved_at,
        "ends_at": r.ends_at,
        "late": r.status in WAITING and now >= r.reserved_at + LATE_AFTER,
        "table_ids": [t.id for t in tables],
        "table_codes": [t.code for t in tables],
    }


def live_floor(branch, *, now: datetime | None = None) -> dict:
    now = now or timezone.now()
    zone = branch_zone(branch)
    local = now.astimezone(zone)
    tomorrow = datetime.combine(local.date() + timedelta(days=1), time.min, tzinfo=zone)
    horizon = max(tomorrow, now + MIN_HORIZON)

    tables = plan_tables(branch)
    rows = list(
        Reservation.objects.filter(branch=branch, status__in=ACTIVE_STATUSES, reserved_at__lt=horizon)
        .filter(
            Q(ends_at__gt=now)
            | Q(status=ReservationStatus.SEATED, reserved_at__gte=now - STALE_AFTER)
        )
        .prefetch_related(Prefetch("tables", queryset=Table.objects.only("id", "code")))
        .order_by("reserved_at", "created_at")
    )
    by_table: dict = defaultdict(list)
    unplaced = []
    for r in rows:
        held = list(r.tables.all())
        for t in held:
            by_table[t.id].append(r)
        # Guests without a table: waiting for one, or seated somewhere staff
        # did not record.
        if not held and (r.status == ReservationStatus.SEATED or r.reserved_at < now + LOOKAHEAD):
            unplaced.append(_summary(r, now=now, zone=zone))

    orders: dict = defaultdict(lambda: {"open": 0, "ready": 0})
    for table_id, status in Order.objects.filter(
        branch=branch,
        floor_table__isnull=False,
        status__in=OPEN_ORDER_STATUSES,
        created_at__gte=now - STALE_AFTER,
    ).values_list("floor_table_id", "status"):
        orders[table_id]["open"] += 1
        if status == OrderStatus.READY:
            orders[table_id]["ready"] += 1

    out = []
    for table in tables:
        here = by_table.get(table.id, [])
        seated = next((r for r in here if r.status == ReservationStatus.SEATED), None)
        due = next((r for r in here if r.status in WAITING and r.reserved_at <= now), None)
        upcoming = [r for r in here if r.status in WAITING and r.reserved_at > now]
        table_orders = orders.get(table.id, {"open": 0, "ready": 0})

        if seated is not None:
            state, current = "seated", seated
        elif due is not None:
            state, current = "due", due
        elif table_orders["open"]:
            state, current = "seated", None
        elif upcoming and upcoming[0].reserved_at - now <= LOOKAHEAD:
            state, current = "reserved", upcoming[0]
        else:
            state, current = "free", None
        following = next((r for r in upcoming if r is not current), None)
        out.append({
            "id": table.id,
            "state": state,
            "reservation": _summary(current, now=now, zone=zone) if current else None,
            "next": _summary(following, now=now, zone=zone) if following else None,
            "orders": table_orders,
        })

    return {
        "now": now,
        "time": local.strftime("%H:%M"),
        "tables": out,
        "unplaced": unplaced,
    }
