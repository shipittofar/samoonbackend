"""A branch's day, table by table, for the staff's timeline view: every
reservation of the branch's local day laid out on the hours it holds each
table, so staff see the gaps between bookings at a glance.

The window is the day's opening hours, widened to every reservation that
falls in the day (staff may seat guests outside the hours); a closed day
without reservations gets the default hours, marked ``closed``.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.db.models import Prefetch
from django.utils import timezone

from floorplans.models import Table
from floorplans.services.live import _summary
from reservations.models import Reservation, ReservationStatus
from reservations.services.slots import _opening, branch_zone
from reservations.services.tables import plan_tables

# Shown on the timeline; cancelled reservations hold nothing.
SHOWN = (
    ReservationStatus.PENDING,
    ReservationStatus.CONFIRMED,
    ReservationStatus.SEATED,
    ReservationStatus.COMPLETED,
    ReservationStatus.NO_SHOW,
)
HOUR = timedelta(hours=1)


def _floor_hour(at: datetime) -> datetime:
    return at.replace(minute=0, second=0, microsecond=0)


def _ceil_hour(at: datetime) -> datetime:
    floored = _floor_hour(at)
    return floored if floored == at else floored + HOUR


def table_timeline(branch, day: date, *, now: datetime | None = None) -> dict:
    now = now or timezone.now()
    zone = branch_zone(branch)
    day_start = datetime.combine(day, time.min, tzinfo=zone)
    day_end = day_start + timedelta(days=1)

    hours = {row.day: row for row in branch.working_hours.all()}
    window = _opening(day, hours, zone)
    closed = window is None
    start, end = window if window else _opening(day, {}, zone)

    rows = list(
        Reservation.objects.filter(
            branch=branch, status__in=SHOWN, reserved_at__gte=day_start, reserved_at__lt=day_end,
        )
        .prefetch_related(Prefetch("tables", queryset=Table.objects.only("id", "code")))
        .order_by("reserved_at", "created_at")
    )
    if rows:
        start = min(start, rows[0].reserved_at)
        end = max(end, max(r.ends_at for r in rows))
    start, end = _floor_hour(start.astimezone(zone)), _ceil_hour(end.astimezone(zone))

    tables = plan_tables(branch)
    known = {t.id for t in tables}
    by_table: dict = {t.id: [] for t in tables}
    unplaced = []
    for r in rows:
        summary = _summary(r, now=now, zone=zone)
        held = [t.id for t in r.tables.all() if t.id in known]
        for table_id in held:
            by_table[table_id].append(summary)
        if not held:
            unplaced.append(summary)

    return {
        "date": day.isoformat(),
        "closed": closed,
        # Hours on the axis are read in the branch's zone.
        "zone": str(zone),
        "start": start,
        "end": end,
        "now": now,
        "tables": [{"id": t.id, "bookings": by_table[t.id]} for t in tables],
        "unplaced": unplaced,
    }
