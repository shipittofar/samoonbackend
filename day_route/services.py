"""Saving the route copy and sending the route alerts.

The four rules (the product owner's decisions of 2026-12-09):
- Alerts only while the customer is on the route: the copy exists from
  "start route" until they end it or the day is over.
- Time to go: ``lead_minutes`` (5, 10 or 15) before the planned time to set
  off for a stop that is not done.
- Order ready: an order made from the route becomes one route alert that
  opens that stop, in place of the usual order notification.
- Running late, by the planned time: 10 minutes after the latest time to set
  off for a booked table or appointment, if the stop before it is still not
  done, "you may be late, move it?" (the server never knows where they are).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from day_route.models import BookingKind, DayRoute, DayRouteBooking, DayRouteStop

logger = logging.getLogger(__name__)

# A "time to go" alert is not sent once the leave time is this far behind.
GO_GRACE = timedelta(minutes=5)
# Planned times are worked out in the browser a little before they reach us.
PLAN_SLACK = timedelta(minutes=2)
# A stop whose leave time moved at least this much gets a new alert.
GO_MOVED = timedelta(minutes=15)
# Late: this long after the latest time to set off.
LATE_AFTER = timedelta(minutes=10)

ACTIVE_RESERVATION = ("pending", "confirmed")
ACTIVE_APPOINTMENT = ("pending", "confirmed")


def zone(name: str) -> ZoneInfo | None:
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        return None


def _at(day: date, tz: ZoneInfo, minutes: int) -> datetime:
    return datetime.combine(day, time(0), tzinfo=tz) + timedelta(minutes=minutes)


def _own_ids(user, kind: str, ids) -> set:
    """The ids among these that really are this customer's own bookings."""
    if not ids:
        return set()
    if kind == BookingKind.ORDER:
        from orders.models import Order as model
    elif kind == BookingKind.RESERVATION:
        from reservations.models import Reservation as model
    else:
        from appointments.models import Appointment as model
    return set(model.objects.filter(id__in=ids, customer=user).values_list("id", flat=True))


@transaction.atomic
def save_route(*, user, day: date, tz: str, lead_minutes: int, stops: list[dict]) -> DayRoute:
    """Replace the customer's route copy with what is left of today's route.

    Alerts already sent stay sent for stops still on it (by task id)."""
    from tenants.models import Branch

    zone_ = zone(tz)
    now = timezone.now()
    route, _ = DayRoute.objects.select_for_update().get_or_create(
        user=user,
        defaults={"day": day, "tz": tz, "planned_from": now, "expires_at": _at(day + timedelta(days=1), zone_, 0)},
    )
    # Alerts already sent on yesterday's route say nothing about today's.
    sent = {s.task_id: (s.go_sent_for, s.late_sent_for) for s in route.stops.all()} if route.day == day else {}
    route.stops.all().delete()
    route.day, route.tz, route.lead_minutes = day, tz, lead_minutes
    route.planned_from = now
    route.expires_at = _at(day + timedelta(days=1), zone_, 0)
    route.save()

    wanted: dict[str, set] = {k: set() for k in BookingKind.values}
    for s in stops:
        for b in s.get("bookings") or ():
            wanted[b["kind"]].add(b["id"])
    own = {kind: _own_ids(user, kind, ids) for kind, ids in wanted.items()}
    branch_ids = {s["branch_id"] for s in stops if s.get("branch_id")}
    branches = set(Branch.objects.filter(id__in=branch_ids).values_list("id", flat=True))

    for position, s in enumerate(stops):
        go_sent_for, late_sent_for = sent.get(s["task_id"], (None, None))
        stop = DayRouteStop.objects.create(
            route=route,
            position=position,
            task_id=s["task_id"],
            place=s["place"],
            branch_id=s["branch_id"] if s.get("branch_id") in branches else None,
            arrive_at=_at(day, zone_, s["arrive_min"]),
            leave_at=_at(day, zone_, s["leave_min"]),
            travel_min=s["travel_min"],
            go_sent_for=go_sent_for,
            late_sent_for=late_sent_for,
        )
        rows = {(b["kind"], b["id"]) for b in s.get("bookings") or () if b["id"] in own[b["kind"]]}
        DayRouteBooking.objects.bulk_create(
            [DayRouteBooking(stop=stop, kind=kind, object_id=oid) for kind, oid in sorted(rows, key=str)]
        )
    return route


def end_route(*, user) -> None:
    DayRoute.objects.filter(user=user).delete()


def route_stop_for_order(order) -> DayRouteStop | None:
    """The stop of the customer's current route this order was made for."""
    if not getattr(order, "customer_id", None):
        return None
    row = (
        DayRouteBooking.objects.filter(
            kind=BookingKind.ORDER,
            object_id=order.id,
            stop__route__user_id=order.customer_id,
            stop__route__expires_at__gt=timezone.now(),
        )
        .select_related("stop__route")
        .first()
    )
    return row.stop if row else None


def clock(dt: datetime, tz: str) -> str:
    return dt.astimezone(zone(tz) or timezone.get_current_timezone()).strftime("%H:%M")


# ── The minute task ──────────────────────────────────────────────────────────


def _booked_times(stops) -> dict[int, tuple[str, datetime, object]]:
    """Per stop: the earliest active booked table or appointment, read from
    the bookings themselves (the business may have moved or cancelled it)."""
    from appointments.models import Appointment
    from reservations.models import Reservation

    want = {BookingKind.RESERVATION: set(), BookingKind.APPOINTMENT: set()}
    for stop in stops:
        for b in stop.bookings.all():
            if b.kind in want:
                want[b.kind].add(b.object_id)
    found: dict = {}
    for r in Reservation.objects.filter(
        id__in=want[BookingKind.RESERVATION], status__in=ACTIVE_RESERVATION
    ).select_related("branch"):
        found[(BookingKind.RESERVATION, r.id)] = (r.reserved_at, r)
    for a in Appointment.objects.filter(
        id__in=want[BookingKind.APPOINTMENT], status__in=ACTIVE_APPOINTMENT
    ).select_related("branch"):
        found[(BookingKind.APPOINTMENT, a.id)] = (a.starts_at, a)
    out: dict[int, tuple[str, datetime, object]] = {}
    for stop in stops:
        for b in stop.bookings.all():
            hit = found.get((b.kind, b.object_id))
            if hit and (stop.id not in out or hit[0] < out[stop.id][1]):
                out[stop.id] = (b.kind, hit[0], hit[1])
    return out


def send_route_alerts(now: datetime | None = None) -> dict:
    from notifications import events

    now = now or timezone.now()
    removed, _ = DayRoute.objects.filter(expires_at__lte=now).delete()

    stops = list(
        DayRouteStop.objects.filter(route__expires_at__gt=now)
        .select_related("route__user", "branch")
        .prefetch_related("bookings")
    )
    go = late = 0
    for stop in stops:
        route = stop.route
        remind_at = stop.leave_at - timedelta(minutes=route.lead_minutes)
        already = stop.go_sent_for is not None and abs(stop.go_sent_for - stop.leave_at) < GO_MOVED
        if (
            not already
            and remind_at <= now < stop.leave_at + GO_GRACE
            and remind_at >= route.planned_from - PLAN_SLACK
        ):
            stop.go_sent_for = stop.leave_at
            stop.save(update_fields=["go_sent_for"])
            events.route_time_to_go(stop)
            go += 1

    # Late: only a stop with one before it on the route (that one is not done).
    booked = _booked_times([s for s in stops if s.position > 0])
    for stop in stops:
        if stop.position == 0 or stop.id not in booked:
            continue
        kind, at, row = booked[stop.id]
        if stop.late_sent_for == at:
            continue
        if at - timedelta(minutes=stop.travel_min) + LATE_AFTER <= now < at:
            stop.late_sent_for = at
            stop.save(update_fields=["late_sent_for"])
            events.route_running_late(stop, kind=kind, at=at, booking=row)
            late += 1
    return {"go": go, "late": late, "removed": removed}
