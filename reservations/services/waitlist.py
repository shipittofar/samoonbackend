"""The waitlist: guests waiting for a table at a branch on one of its days.

- Walk-ins: staff add guests at the door when no table is free. The list
  shows, for each, the tables that fit them now; staff call them (the guest
  is told when they have an account) and seat them.
- Online: a guest whose time is full joins the list for that time. When a
  table frees up then, staff book it for them and the guest is told.

Nothing is given away without staff. Entries still waiting when their day is
over expire (automation.close_past).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from access.authorization.console_workspace import authorize_console_branch
from core.exceptions import (
    BranchNotFoundException,
    PartySizeExceedsCapacityException,
    ReservationsDisabledException,
    ReservationTableUnavailableException,
    WaitlistAlreadyJoinedException,
    WaitlistEntryClosedException,
    WaitlistEntryNotFoundException,
    WaitlistTimeOpenException,
    WaitlistTimeUnavailableException,
)
from core.ws.publisher import schedule_console_event_on_commit
from floorplans.models import Table
from notifications import events as notification_events
from notifications.live import push_changes
from orders.models import Order
from reservations.models import (
    ACTIVE_WAITLIST,
    Reservation,
    ReservationSource,
    ReservationStatus,
    WaitlistEntry,
    WaitlistSource,
    WaitlistStatus,
)
from reservations.selectors import ReservationsDataAccessLayer
from reservations.services.rules import rules_for
from reservations.services.slots import SlotStatus, branch_zone, day_slots
from reservations.services.tables import TableBook

WAITLIST_CHANGED = "waitlist.changed"
# The most tables shown as fitting one guest.
FITS_SHOWN = 5
# Online guests may be called and seated this long before the time they wanted.
EARLY_SEATING = timedelta(minutes=60)
MANAGE = ("reservations.manage",)
VIEW = ("reservations.view", "reservations.manage")


def _today(branch, now: datetime):
    return now.astimezone(branch_zone(branch)).date()


def _seatable(entry: WaitlistEntry, now: datetime) -> bool:
    """Whether the guests can be called and seated now: walk-ins, and online
    guests whose time has come (or soon will)."""
    return entry.wanted_at is None or entry.wanted_at <= now + EARLY_SEATING


def _changed(entry: WaitlistEntry) -> None:
    """Staff's open lists and the guest's own pages refetch."""
    push_changes([entry.customer_id], ["reservations"])
    schedule_console_event_on_commit(
        tenant_id=entry.branch.tenant_id,
        branch_id=entry.branch_id,
        event_type=WAITLIST_CHANGED,
        data={
            "tenant_id": str(entry.branch.tenant_id),
            "branch_id": str(entry.branch_id),
            "entry_id": str(entry.id),
            "status": entry.status,
        },
    )


# ── Guests ───────────────────────────────────────────────────────────────────


def join_online(*, customer, branch_id: UUID, day, at, party_size: int, guest_name: str, guest_phone: str,
                notes: str = "", now: datetime | None = None) -> WaitlistEntry:
    """Put the guest on the list for a full time of the branch's ``day``."""
    now = now or timezone.now()
    dal = ReservationsDataAccessLayer()
    branch = dal.get_active_branch(branch_id)
    if branch is None:
        raise BranchNotFoundException()
    if not branch.reservations_enabled:
        raise ReservationsDisabledException()
    if branch.max_capacity is not None and party_size > branch.max_capacity:
        raise PartySizeExceedsCapacityException()
    wanted = datetime.combine(day, at, tzinfo=branch_zone(branch))
    with transaction.atomic():
        dal.lock_branch(branch.id)
        status = dict(day_slots(branch, day, party_size=party_size, now=now)).get(wanted)
        if status == SlotStatus.AVAILABLE:
            raise WaitlistTimeOpenException()
        if status != SlotStatus.FULL:
            raise WaitlistTimeUnavailableException()
        if WaitlistEntry.objects.filter(
            customer=customer, branch=branch, day=day, status__in=ACTIVE_WAITLIST,
        ).exists():
            raise WaitlistAlreadyJoinedException()
        entry = WaitlistEntry.objects.create(
            branch=branch, customer=customer, source=WaitlistSource.ONLINE, day=day, wanted_at=wanted,
            party_size=party_size, guest_name=guest_name.strip(), guest_phone=guest_phone.strip(),
            notes=notes.strip(),
        )
        _changed(entry)
        notification_events.waitlist_joined(entry)
    return entry


def my_entries(customer) -> list[WaitlistEntry]:
    """The guest's entries still waiting (or called)."""
    return list(
        WaitlistEntry.objects.filter(customer=customer, status__in=ACTIVE_WAITLIST)
        .select_related("branch", "called_table")
        .order_by("day", "wanted_at", "created_at")
    )


def leave(*, customer, entry_id: UUID) -> WaitlistEntry:
    with transaction.atomic():
        entry = (
            WaitlistEntry.objects.select_for_update().select_related("branch")
            .filter(pk=entry_id, customer=customer).first()
        )
        if entry is None:
            raise WaitlistEntryNotFoundException()
        if entry.status not in ACTIVE_WAITLIST:
            raise WaitlistEntryClosedException()
        entry.status = WaitlistStatus.LEFT
        entry.save(update_fields=["status", "updated_at"])
        _changed(entry)
    return entry


def position(entry: WaitlistEntry) -> int:
    """1 for the first in line: walk-ins among the day's walk-ins, online
    guests among those wanting the same time."""
    same = WaitlistEntry.objects.filter(
        branch_id=entry.branch_id, day=entry.day, status__in=ACTIVE_WAITLIST, source=entry.source,
        created_at__lt=entry.created_at,
    )
    if entry.wanted_at is not None:
        same = same.filter(wanted_at=entry.wanted_at)
    return same.count() + 1


# ── Staff ────────────────────────────────────────────────────────────────────


def _entry_for_staff(*, user, tenant_id: UUID, entry_id: UUID, permissions=MANAGE) -> WaitlistEntry:
    entry = (
        WaitlistEntry.objects.select_for_update().select_related("branch", "branch__tenant")
        .filter(pk=entry_id, branch__tenant_id=tenant_id).first()
    )
    if entry is None:
        raise WaitlistEntryNotFoundException()
    authorize_console_branch(user=user, tenant_id=tenant_id, branch_id=entry.branch_id, permission_slugs=permissions)
    return entry


def branch_list(*, user, tenant_id: UUID, branch_id: UUID, day=None, now: datetime | None = None) -> dict:
    """The branch's list for a local day (default today): who is waiting, in
    order, with the tables that fit each now (walk-ins) or at the time they
    wanted (online); and how many were seated, booked or left."""
    now = now or timezone.now()
    branch = authorize_console_branch(user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=VIEW)
    day = day or _today(branch, now)
    rows = list(
        WaitlistEntry.objects.filter(branch=branch, day=day)
        .select_related("called_table")
        .order_by("created_at")
    )
    active = [e for e in rows if e.status in ACTIVE_WAITLIST]
    fits = fitting_tables(branch, active, now=now)
    done: dict = {}
    for e in rows:
        if e.status not in ACTIVE_WAITLIST:
            done[e.status] = done.get(e.status, 0) + 1
    return {
        "date": day.isoformat(),
        "now": now,
        "entries": [{"entry": e, "fits": fits.get(e.id, [])} for e in active],
        "done": done,
    }


def _busy_now(branch, now: datetime) -> set:
    """Tables with guests at them now, whatever the clock says: seated
    reservations (also past their end) and open dine-in orders."""
    from floorplans.services.live import OPEN_ORDER_STATUSES, STALE_AFTER

    seated = Reservation.tables.through.objects.filter(
        reservation__branch=branch, reservation__status=ReservationStatus.SEATED,
        reservation__reserved_at__gte=now - STALE_AFTER,
    ).values_list("table_id", flat=True)
    ordering = Order.objects.filter(
        branch=branch, floor_table__isnull=False, status__in=OPEN_ORDER_STATUSES, created_at__gte=now - STALE_AFTER,
    ).values_list("floor_table_id", flat=True)
    return {*seated, *ordering}


def fitting_tables(branch, entries: list[WaitlistEntry], *, now: datetime) -> dict:
    """For each entry, the tables staff could give it, best first: free now
    for walk-ins (long enough to sit), free over the wanted time for online
    guests. Tables not offered online count: staff decide."""
    from reservations.services.reservations_bll import WALK_IN_SHORTEST

    if not entries:
        return {}
    length = timedelta(minutes=rules_for(branch)["duration_minutes"])
    out = {}
    book_now = None
    busy = None
    for entry in entries:
        if entry.wanted_at is None or entry.wanted_at <= now:
            if book_now is None:
                book_now = TableBook(branch, now, now + length)
                busy = _busy_now(branch, now)
            if not book_now.tables:
                return {}
            free = book_now.free(now, now + timedelta(minutes=WALK_IN_SHORTEST), entry.party_size, online=False)
            tables = [t for t in free if t.id not in busy]
        else:
            start, end = entry.wanted_at, entry.wanted_at + length
            book = TableBook(branch, start, end, tables=book_now.tables if book_now else None)
            if not book.tables:
                return {}
            tables = book.free(start, end, entry.party_size, online=False)
        out[entry.id] = tables[:FITS_SHOWN]
    return out


def add_walk_in(*, user, tenant_id: UUID, branch_id: UUID, party_size: int, guest_name: str = "",
                guest_phone: str = "", notes: str = "", now: datetime | None = None) -> WaitlistEntry:
    now = now or timezone.now()
    branch = authorize_console_branch(user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=MANAGE)
    entry = WaitlistEntry.objects.create(
        branch=branch, source=WaitlistSource.WALK_IN, day=_today(branch, now), party_size=party_size,
        guest_name=guest_name.strip(), guest_phone=guest_phone.strip(), notes=notes.strip(), added_by=user,
    )
    _changed(entry)
    return entry


def call(*, user, tenant_id: UUID, entry_id: UUID, table_id: UUID | None = None,
         now: datetime | None = None) -> WaitlistEntry:
    """Tell guests their table is ready now (``table_id``: which one).
    Guests with an account get a notification; others are called in person."""
    now = now or timezone.now()
    with transaction.atomic():
        entry = _entry_for_staff(user=user, tenant_id=tenant_id, entry_id=entry_id)
        if entry.status not in ACTIVE_WAITLIST or not _seatable(entry, now):
            raise WaitlistEntryClosedException()
        table = None
        if table_id is not None:
            table = Table.objects.filter(pk=table_id, plan__branch_id=entry.branch_id).first()
            if table is None:
                raise ReservationTableUnavailableException()
        entry.status = WaitlistStatus.CALLED
        entry.called_at = now
        entry.called_table = table
        entry.save(update_fields=["status", "called_at", "called_table", "updated_at"])
        _changed(entry)
        notification_events.waitlist_called(entry, actor=user)
    return entry


def seat(*, user, tenant_id: UUID, entry_id: UUID, table_ids: list, now: datetime | None = None) -> WaitlistEntry:
    """Seat guests from the list at these tables now."""
    from reservations.services.reservations_bll import ReservationsBusinessLogicLayer

    now = now or timezone.now()
    with transaction.atomic():
        entry = _entry_for_staff(user=user, tenant_id=tenant_id, entry_id=entry_id)
        if entry.status not in ACTIVE_WAITLIST or not _seatable(entry, now):
            raise WaitlistEntryClosedException()
        reservation = ReservationsBusinessLogicLayer().seat_walk_in(
            user=user, tenant_id=tenant_id, branch_id=entry.branch_id, table_ids=table_ids,
            party_size=entry.party_size, guest_name=entry.guest_name, guest_phone=entry.guest_phone,
            notes=entry.notes, customer=entry.customer,
        )
        entry.status = WaitlistStatus.SEATED
        entry.reservation = reservation
        entry.save(update_fields=["status", "reservation", "updated_at"])
        _changed(entry)
    return entry


def book(*, user, tenant_id: UUID, entry_id: UUID, table_id: UUID, now: datetime | None = None) -> WaitlistEntry:
    """A table freed up at the time online guests wanted: book it for them
    (confirmed) and tell them."""
    from reservations.services.reservations_bll import ReservationsBusinessLogicLayer

    now = now or timezone.now()
    bll = ReservationsBusinessLogicLayer()
    with transaction.atomic():
        entry = _entry_for_staff(user=user, tenant_id=tenant_id, entry_id=entry_id)
        # Once the time has come staff seat them instead.
        if entry.status not in ACTIVE_WAITLIST or entry.wanted_at is None or entry.wanted_at <= now:
            raise WaitlistEntryClosedException()
        branch = entry.branch
        bll.dal.lock_branch(branch.id)
        minutes = rules_for(branch)["duration_minutes"]
        start, end = entry.wanted_at, entry.wanted_at + timedelta(minutes=minutes)
        free = TableBook(branch, start, end).free(start, end, entry.party_size, online=False)
        table = next((t for t in free if t.id == table_id), None)
        if table is None:
            raise ReservationTableUnavailableException()
        reservation = bll.dal.create_reservation(
            branch=branch, customer=entry.customer, guest_name=entry.guest_name, guest_phone=entry.guest_phone,
            party_size=entry.party_size, reserved_at=start, duration_minutes=minutes, notes=entry.notes,
            status=ReservationStatus.CONFIRMED, source=ReservationSource.ONLINE,
        )
        reservation.tables.set([table])
        bll._schedule_changed(reservation)
        entry.status = WaitlistStatus.BOOKED
        entry.reservation = reservation
        entry.save(update_fields=["status", "reservation", "updated_at"])
        _changed(entry)
        notification_events.waitlist_booked(entry, actor=user)
    return entry


def remove(*, user, tenant_id: UUID, entry_id: UUID) -> WaitlistEntry:
    """The guests left, or staff take them off the list."""
    with transaction.atomic():
        entry = _entry_for_staff(user=user, tenant_id=tenant_id, entry_id=entry_id)
        if entry.status not in ACTIVE_WAITLIST:
            raise WaitlistEntryClosedException()
        entry.status = WaitlistStatus.LEFT
        entry.save(update_fields=["status", "updated_at"])
        _changed(entry)
    return entry


# ── Automation ───────────────────────────────────────────────────────────────


def expire_past(now: datetime | None = None) -> int:
    """Close entries still waiting once their branch's day is over."""
    now = now or timezone.now()
    # No zone is more than a day ahead of UTC: later days can't be over yet.
    candidates = WaitlistEntry.objects.filter(
        status__in=ACTIVE_WAITLIST, day__lte=now.date(),
    ).select_related("branch")
    expired = [e.id for e in candidates if e.day < _today(e.branch, now)]
    if expired:
        WaitlistEntry.objects.filter(id__in=expired, status__in=ACTIVE_WAITLIST).update(
            status=WaitlistStatus.EXPIRED, updated_at=now,
        )
    return len(expired)
