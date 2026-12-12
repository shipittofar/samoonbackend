"""How a branch's tables were used over some days: guests seated at each
table, how often it turned over, how much of the opening hours it was taken
and how many of its seats were filled, plus arrivals by hour of the day.

Counted: reservations whose guests came (seated or completed), walk-ins
included. No-shows are counted apart. Time taken counts only within the
branch's opening hours (and not past now), so occupancy stays within 0..1.
A reservation at several tables takes each of them for its whole stay, and
its guests are shared out by the tables' seats. Reservations without a
table count in the totals only.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time, timedelta

from django.db.models import Prefetch
from django.utils import timezone

from floorplans.models import Table
from reservations.models import Reservation, ReservationSource, ReservationStatus
from reservations.services.slots import _opening, branch_zone
from reservations.services.tables import plan_tables

MAX_DAYS = 92
DEFAULT_DAYS = 30
CAME = (ReservationStatus.SEATED, ReservationStatus.COMPLETED)


def default_range(branch, days: int = DEFAULT_DAYS, *, now: datetime | None = None) -> tuple[date, date]:
    """The last ``days`` of the branch's local calendar, today included."""
    today = (now or timezone.now()).astimezone(branch_zone(branch)).date()
    return today - timedelta(days=days - 1), today


def _overlap(a0: datetime, a1: datetime, windows) -> float:
    """Minutes of [a0, a1) inside the opening windows."""
    total = 0.0
    for w0, w1 in windows:
        lo, hi = max(a0, w0), min(a1, w1)
        if hi > lo:
            total += (hi - lo).total_seconds() / 60
    return total


def table_stats(branch, first: date, last: date, *, now: datetime | None = None) -> dict:
    now = now or timezone.now()
    zone = branch_zone(branch)
    start = datetime.combine(first, time.min, tzinfo=zone)
    end = datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone)
    until = min(end, now)

    # Opening windows inside the range (the day before too: hours past midnight).
    hours = {row.day: row for row in branch.working_hours.all()}
    windows, open_days = [], set()
    day = first - timedelta(days=1)
    while day <= last:
        window = _opening(day, hours, zone)
        if window is not None:
            w0, w1 = max(window[0], start), min(window[1], until)
            if w1 > w0:
                windows.append((w0, w1))
                open_days.add(w0.astimezone(zone).date())
        day += timedelta(days=1)
    open_minutes = sum((w1 - w0).total_seconds() / 60 for w0, w1 in windows)

    tables = plan_tables(branch)
    rows = {
        t.id: {"visits": 0, "guests": 0.0, "no_shows": 0, "walk_ins": 0, "minutes": 0.0}
        for t in tables
    }
    totals = {"visits": 0, "guests": 0, "no_shows": 0, "walk_ins": 0}
    by_hour: dict = defaultdict(lambda: {"visits": 0, "guests": 0})

    reservations = (
        Reservation.objects.filter(branch=branch, reserved_at__gte=start, reserved_at__lt=end)
        .filter(status__in=(*CAME, ReservationStatus.NO_SHOW))
        .prefetch_related(Prefetch("tables", queryset=Table.objects.only("id", "seats")))
    )
    for r in reservations:
        held = [t for t in r.tables.all() if t.id in rows]
        if r.status == ReservationStatus.NO_SHOW:
            totals["no_shows"] += 1
            for t in held:
                rows[t.id]["no_shows"] += 1
            continue
        walk_in = r.source == ReservationSource.WALK_IN
        totals["visits"] += 1
        totals["guests"] += r.party_size
        totals["walk_ins"] += walk_in
        hour = by_hour[r.reserved_at.astimezone(zone).hour]
        hour["visits"] += 1
        hour["guests"] += r.party_size
        seats = sum(t.seats for t in held) or 1
        minutes = _overlap(r.reserved_at, min(r.ends_at, until), windows)
        for t in held:
            row = rows[t.id]
            row["visits"] += 1
            row["walk_ins"] += walk_in
            row["guests"] += r.party_size * t.seats / seats
            row["minutes"] += minutes

    days = len(open_days)
    out = []
    for t in tables:
        row = rows[t.id]
        out.append({
            "id": t.id,
            "code": t.code,
            "name": t.name,
            "seats": t.seats,
            "floor_id": t.floor_id,
            "floor_name": t.floor.name,
            "visits": row["visits"],
            "guests": round(row["guests"]),
            "no_shows": row["no_shows"],
            "walk_ins": row["walk_ins"],
            "occupied_minutes": round(row["minutes"]),
            "occupancy": round(min(1.0, row["minutes"] / open_minutes), 3) if open_minutes else 0.0,
            "turns_per_day": round(row["visits"] / days, 2) if days else 0.0,
            # Of the seats at its visits, how many had a guest.
            "seat_fill": round(min(1.0, row["guests"] / (row["visits"] * t.seats)), 3) if row["visits"] else 0.0,
        })
    taken = sum(r["minutes"] for r in rows.values())
    return {
        "from": first,
        "to": last,
        "open_days": days,
        "open_minutes": round(open_minutes),
        "tables": out,
        "totals": {
            **totals,
            "occupancy": round(min(1.0, taken / (open_minutes * len(tables))), 3) if open_minutes and tables else 0.0,
            "average_party": round(totals["guests"] / totals["visits"], 1) if totals["visits"] else 0.0,
        },
        "hours": [{"hour": h, **by_hour[h]} for h in sorted(by_hour)],
    }
