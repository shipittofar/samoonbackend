"""Which times a branch can be booked for, and how long a reservation can run.

Slots lie inside the branch's working hours, in the branch's own time zone;
their spacing, length and horizon come from reservations.services.rules. Two
limits apply to everything running at the same moment: the guests
(``branch.max_capacity``) and the number of reservations (``max_concurrent``).
A branch with a floor plan is also booked by table (reservations.services.
tables): a time needs a free table that suits the party. A branch with no
floor plan that set neither limit takes one reservation at a time, so a
booked time is taken for everybody else.
"""
from __future__ import annotations

from datetime import date as date_type
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from reservations.models import Reservation, ReservationStatus
from reservations.services.rules import LIMITS, rules_for
from reservations.services.tables import TableBook

# A branch that never filled in its working hours.
DEFAULT_OPEN, DEFAULT_CLOSE = time(12, 0), time(22, 0)
ACTIVE_STATUSES = (ReservationStatus.PENDING, ReservationStatus.CONFIRMED, ReservationStatus.SEATED)
LONGEST = timedelta(minutes=LIMITS["duration_minutes"][1])
# Reservations at once when the branch set no guest capacity, no max_concurrent
# and has no floor plan tables.
DEFAULT_MAX_CONCURRENT = 1


class SlotStatus:
    AVAILABLE = "available"
    FULL = "full"  # already booked up for this party
    PAST = "past"  # too soon to book (before now + lead time)


def branch_zone(branch) -> ZoneInfo:
    """The branch's time zone. "UTC" is the untouched model default, not a
    place, so it means the platform's BUSINESS_TIME_ZONE."""
    name = (getattr(branch, "time_zone", "") or "").strip()
    if name and name != "UTC":
        try:
            return ZoneInfo(name)
        except (KeyError, ValueError, OSError):
            pass
    return ZoneInfo(settings.BUSINESS_TIME_ZONE)


class Occupancy:
    """What is already booked at a branch between two moments."""

    def __init__(self, branch, start: datetime, end: datetime, rules: dict, *, exclude_id=None):
        self.max_guests = branch.max_capacity
        self.max_reservations = rules["max_concurrent"]
        self.tables = TableBook(branch, start, end, exclude_id=exclude_id)
        if self.max_guests is None and self.max_reservations is None and not self.tables.enabled:
            self.max_reservations = DEFAULT_MAX_CONCURRENT
        qs = Reservation.objects.filter(
            branch=branch, status__in=ACTIVE_STATUSES, reserved_at__lt=end, ends_at__gt=start
        )
        if exclude_id:
            qs = qs.exclude(id=exclude_id)
        self.rows = list(qs.values_list("reserved_at", "ends_at", "party_size"))

    def _fits_at(self, moment: datetime, guests: int) -> bool:
        running = [size for start, end, size in self.rows if start <= moment < end]
        if self.max_guests is not None and sum(running) + guests > self.max_guests:
            return False
        return self.max_reservations is None or len(running) + 1 <= self.max_reservations

    def free_until(self, start: datetime, limit: datetime, guests: int) -> datetime:
        """The latest end (up to ``limit``) a reservation from ``start`` could
        have; ``start`` itself when there is no room at all."""
        # Occupancy only grows when another reservation begins.
        moments = sorted({start, *(s for s, _, _ in self.rows if start < s < limit)})
        for moment in moments:
            if not self._fits_at(moment, guests):
                return moment
        return limit

    def fits(self, start: datetime, end: datetime, guests: int) -> bool:
        if self.free_until(start, end, guests) < end:
            return False
        return not self.tables.enabled or bool(self.tables.free(start, end, guests))


def _opening(day: date_type, hours: dict, zone: ZoneInfo):
    """(opens, closes) of one day as aware datetimes, or None when closed."""
    if hours:
        row = hours.get(day.weekday())
        if row is None or row.is_closed or row.open_time is None or row.close_time is None:
            return None
        opens, closes = row.open_time, row.close_time
    else:
        opens, closes = DEFAULT_OPEN, DEFAULT_CLOSE
    start = datetime.combine(day, opens, tzinfo=zone)
    # Closing at or before opening means after midnight (18:00-02:00).
    end = datetime.combine(day + timedelta(days=1) if closes <= opens else day, closes, tzinfo=zone)
    return start, end


def day_slots(
    branch, day: date_type, *, party_size: int = 1, now=None, rules: dict | None = None, exclude_id=None
) -> list[tuple[datetime, str]]:
    """Every start time of the branch's local ``day`` with its SlotStatus,
    earliest first; empty when the day can't be booked at all (closed, past,
    too far ahead). ``exclude_id``: a reservation being moved, which does not
    block itself."""
    now = now or timezone.now()
    rules = rules or rules_for(branch)
    zone = branch_zone(branch)
    if not 0 <= (day - now.astimezone(zone).date()).days <= rules["max_days_ahead"]:
        return []
    step = timedelta(minutes=rules["slot_minutes"])
    length = timedelta(minutes=rules["duration_minutes"])
    last = timedelta(minutes=rules["last_before_close_minutes"])
    lead = timedelta(minutes=rules["lead_minutes"])

    hours = {row.day: row for row in branch.working_hours.all()}
    day_start = datetime.combine(day, time.min, tzinfo=zone)
    busy = Occupancy(branch, day_start, day_start + timedelta(days=1) + length, rules, exclude_id=exclude_id)
    slots: dict[datetime, str] = {}
    # Yesterday too: its opening hours may run past midnight into this day.
    for opening_day in (day - timedelta(days=1), day):
        window = _opening(opening_day, hours, zone)
        if window is None:
            continue
        at, end = window
        while at < end and at + last <= end:
            if at.date() == day:
                if at < now + lead:
                    slots[at] = SlotStatus.PAST
                elif busy.fits(at, at + length, party_size):
                    slots[at] = SlotStatus.AVAILABLE
                else:
                    slots[at] = SlotStatus.FULL
            at += step
    return sorted(slots.items())


def available_slots(branch, day: date_type, **kwargs) -> list[datetime]:
    """Bookable start times on the branch's local ``day``, earliest first."""
    return [at for at, status in day_slots(branch, day, **kwargs) if status == SlotStatus.AVAILABLE]


def longest_end(reservation) -> datetime:
    """The latest moment this reservation could be extended to."""
    branch = reservation.branch
    limit = reservation.reserved_at + LONGEST
    busy = Occupancy(branch, reservation.reserved_at, limit, rules_for(branch), exclude_id=reservation.id)
    end = busy.free_until(reservation.reserved_at, limit, reservation.party_size)
    # Its tables must stay free too.
    held = [t.id for t in reservation.tables.all()]
    return min(end, busy.tables.free_until(held, reservation.reserved_at, limit)) if held else end
