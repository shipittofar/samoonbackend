from datetime import datetime, time, timedelta
from typing import Optional
from uuid import UUID

from django.db import transaction
from django.utils import timezone
from django.db.models import Count, Q

from access.authorization.console_workspace import (
    RESERVATIONS_CONSOLE_PERMISSIONS,
    authorize_console_branch,
    user_has_console_permissions,
)
from core.exceptions import (
    BranchNotFoundException,
    FloorTableNotFoundException,
    PermissionDeniedException,
    ReservationAlreadyBookedException,
    ReservationDurationUnavailableException,
    ReservationNotAdjustableException,
    ReservationTimeUnavailableException,
    InvalidReservationStatusTransitionException,
    PartySizeExceedsCapacityException,
    ReservationNotCancellableException,
    ReservationNotFoundException,
    ReservationNotMovableException,
    ReservationsDisabledException,
    ReservationTableUnavailableException,
)
from core.ws.publisher import RESERVATION_CHANGED, schedule_console_event_on_commit
from floorplans.models import Table
from notifications import events as notification_events
from notifications.live import push_changes
from reservations.models import Reservation, ReservationSource, ReservationStatus
from reservations.selectors import ReservationsDataAccessLayer
from reservations.services.rules import rules_for
from reservations.services.slots import (
    ACTIVE_STATUSES,
    SlotStatus,
    available_slots,
    branch_zone,
    day_slots,
    longest_end,
)
from reservations.services.tables import TableBook, suits


CANCELLABLE_STATUSES = {ReservationStatus.PENDING, ReservationStatus.CONFIRMED}
# Minutes walk-in guests need at least before the tables' next reservation.
WALK_IN_SHORTEST = 30

STATUS_TRANSITIONS = {
    ReservationStatus.PENDING: {
        ReservationStatus.CONFIRMED,
        ReservationStatus.CANCELLED,
    },
    ReservationStatus.CONFIRMED: {
        ReservationStatus.SEATED,
        ReservationStatus.CANCELLED,
        ReservationStatus.NO_SHOW,
    },
    ReservationStatus.SEATED: {
        ReservationStatus.COMPLETED,
        ReservationStatus.CANCELLED,
    },
    ReservationStatus.COMPLETED: set(),
    ReservationStatus.CANCELLED: set(),
    ReservationStatus.NO_SHOW: set(),
}


class ReservationsBusinessLogicLayer:
    def __init__(self, dal: Optional[ReservationsDataAccessLayer] = None):
        self.dal = dal or ReservationsDataAccessLayer()

    def create_reservation(self, *, customer, validated_data: dict) -> Reservation:
        branch = self.dal.get_active_branch(validated_data["branch_id"])
        if branch is None:
            raise BranchNotFoundException()
        if not branch.reservations_enabled:
            raise ReservationsDisabledException()

        party_size = validated_data["party_size"]
        if branch.max_capacity is not None and party_size > branch.max_capacity:
            raise PartySizeExceedsCapacityException()

        zone = branch_zone(branch)
        reserved_at = validated_data.get("reserved_at") or datetime.combine(
            validated_data["date"], validated_data["time"], tzinfo=zone
        )

        with transaction.atomic():
            self.dal.lock_branch(branch.id)
            day = reserved_at.astimezone(zone).date()
            rules = rules_for(branch)
            if reserved_at not in available_slots(branch, day, party_size=party_size, rules=rules):
                raise ReservationTimeUnavailableException()
            ends_at = reserved_at + timedelta(minutes=rules["duration_minutes"])
            if Reservation.objects.filter(
                customer=customer, branch=branch, status__in=ACTIVE_STATUSES,
                ends_at__gt=reserved_at, reserved_at__lt=ends_at,
            ).exists():
                raise ReservationAlreadyBookedException()
            table = self._table_for(branch, reserved_at, ends_at, party_size, prefer=validated_data.get("table_id"))
            reservation = self.dal.create_reservation(
                branch=branch,
                customer=customer,
                guest_name=validated_data["guest_name"],
                guest_phone=validated_data["guest_phone"],
                party_size=party_size,
                reserved_at=reserved_at,
                duration_minutes=rules["duration_minutes"],
                notes=validated_data.get("notes", ""),
                status=ReservationStatus.PENDING,
            )
            if table is not None:
                reservation.tables.set([table])
            self._schedule_changed(reservation)
            notification_events.reservation_created(reservation)

        return self.dal.get_by_id(reservation.id)

    def get_available_slots(self, *, branch_id: UUID, day, party_size: int = 1, detail: bool = False) -> list:
        """Bookable local times ("19:30") of one day. Public.
        ``detail``: every time of the day as {"time", "status"} (SlotStatus),
        so a full or passed time can be shown as taken."""
        branch = self.dal.get_active_branch(branch_id)
        if branch is None:
            raise BranchNotFoundException()
        if not branch.reservations_enabled:
            raise ReservationsDisabledException()
        slots = day_slots(branch, day, party_size=party_size)
        if detail:
            return [{"time": at.strftime("%H:%M"), "status": status} for at, status in slots]
        return [at.strftime("%H:%M") for at, status in slots if status == SlotStatus.AVAILABLE]

    # ── Console ──────────────────────────────────────────────────────────────

    def _viewable_branches(self, *, user, tenant_id: UUID, branch_id: UUID | None = None) -> list:
        if branch_id is not None:
            return [
                authorize_console_branch(
                    user=user, tenant_id=tenant_id, branch_id=branch_id,
                    permission_slugs=RESERVATIONS_CONSOLE_PERMISSIONS,
                )
            ]
        branches = [
            b for b in self.dal.branches_of_tenant(tenant_id)
            if user_has_console_permissions(
                user=user, tenant_id=tenant_id, branch_id=b.id, permission_slugs=RESERVATIONS_CONSOLE_PERMISSIONS
            )
        ]
        if not branches:
            raise PermissionDeniedException()
        return branches

    def list_console_reservations(
        self, *, user, tenant_id: UUID, branch_id=None, day=None, date_from=None, date_to=None,
        status: str = "", search: str = "", customer_id=None,
    ):
        """(queryset, {status: count}) for the branches ``user`` may view.
        ``day``, or the days ``date_from``..``date_to`` (both included, either
        open), are each branch's local days; counts ignore the status filter."""
        branches = self._viewable_branches(user=user, tenant_id=tenant_id, branch_id=branch_id)
        qs = self.dal.list_for_branches([b.id for b in branches])
        if customer_id is not None:
            qs = qs.filter(customer_id=customer_id).order_by("-reserved_at", "-created_at")
        if day is not None:
            date_from = date_to = day
        if date_from is not None or date_to is not None:
            in_range = Q()
            for branch in branches:
                zone = branch_zone(branch)
                when = Q(branch_id=branch.id)
                if date_from is not None:
                    when &= Q(reserved_at__gte=datetime.combine(date_from, time.min, tzinfo=zone))
                if date_to is not None:
                    when &= Q(reserved_at__lt=datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=zone))
                in_range |= when
            qs = qs.filter(in_range)
        if search:
            qs = qs.filter(
                Q(guest_name__icontains=search) | Q(guest_phone__icontains=search) | Q(notes__icontains=search)
            )
        counts = dict(qs.order_by().values_list("status").annotate(n=Count("id")))
        if status:
            qs = qs.filter(status=status)
        return qs, counts

    def get_console_reservation(self, *, user, tenant_id: UUID, reservation_id: UUID) -> Reservation:
        reservation = self.dal.get_by_id(reservation_id)
        if reservation is None or reservation.branch.tenant_id != tenant_id:
            raise ReservationNotFoundException()
        authorize_console_branch(
            user=user, tenant_id=tenant_id, branch_id=reservation.branch_id,
            permission_slugs=RESERVATIONS_CONSOLE_PERMISSIONS,
        )
        return reservation

    def list_customer_reservations(self, *, customer):
        """The customer's own reservations at every business, latest first."""
        return self.dal.list_for_customer(customer)

    def cancel_reservation(self, *, customer, reservation_id: UUID) -> Reservation:
        with transaction.atomic():
            reservation = self.dal.get_for_update(reservation_id)
            if reservation is None or reservation.customer_id != customer.id:
                raise ReservationNotFoundException()

            if reservation.status == ReservationStatus.CANCELLED:
                return reservation
            if reservation.status not in CANCELLABLE_STATUSES:
                raise ReservationNotCancellableException()

            self.dal.update_reservation_fields(
                reservation, status=ReservationStatus.CANCELLED
            )
            self._schedule_changed(reservation)
            notification_events.reservation_status_changed(reservation, actor=customer)

        return self.dal.get_by_id(reservation.id)

    @staticmethod
    def can_change(reservation: Reservation) -> bool:
        """Whether the customer may still move or change it: open and not started."""
        return reservation.status in CANCELLABLE_STATUSES and reservation.reserved_at > timezone.now()

    def reschedule_reservation(self, *, customer, reservation_id: UUID, day=None, at: time) -> Reservation:
        """The customer moves their own open reservation to another free time
        (e.g. running late on a day route); its day stays unless given."""
        changes = {"time": at}
        if day is not None:
            changes["date"] = day
        return self.change_reservation(customer=customer, reservation_id=reservation_id, changes=changes)

    def change_reservation(self, *, customer, reservation_id: UUID, changes: dict) -> Reservation:
        """The customer changes their own open reservation: its ``date``,
        ``time``, ``party_size``, ``table_id`` (None: any table) or ``notes``.
        A new time or party size gets the same checks as a new booking, and a
        table that suits it: the one it has while that stays free and suits
        them, the one asked for, else the best free one. It keeps its status,
        and the business is told."""
        with transaction.atomic():
            reservation = self.dal.get_for_update(reservation_id)
            if reservation is None or reservation.customer_id != customer.id:
                raise ReservationNotFoundException()
            if not self.can_change(reservation):
                raise ReservationNotMovableException()
            branch = reservation.branch
            if not branch.reservations_enabled:
                raise ReservationsDisabledException()
            zone = branch_zone(branch)
            local = reservation.reserved_at.astimezone(zone)
            day = changes.get("date") or local.date()
            at = changes.get("time") or local.time()
            new_at = datetime.combine(day, at.replace(second=0, microsecond=0), tzinfo=zone)
            guests = changes.get("party_size") or reservation.party_size
            notes = changes.get("notes", reservation.notes)
            current = [t.id for t in reservation.tables.all()]
            wanted = changes.get("table_id")
            new_table = wanted is not None and current != [wanted]
            if new_at == reservation.reserved_at and guests == reservation.party_size and not new_table:
                if notes != reservation.notes:
                    self.dal.update_reservation_fields(reservation, notes=notes)
                    self._schedule_changed(reservation)
                return self.dal.get_by_id(reservation.id)

            if branch.max_capacity is not None and guests > branch.max_capacity:
                raise PartySizeExceedsCapacityException()
            self.dal.lock_branch(branch.id)
            rules = rules_for(branch)
            if new_at not in available_slots(branch, day, party_size=guests, rules=rules, exclude_id=reservation.id):
                raise ReservationTimeUnavailableException()
            ends_at = new_at + timedelta(minutes=reservation.duration_minutes)
            if Reservation.objects.filter(
                customer=customer, branch=branch, status__in=ACTIVE_STATUSES,
                ends_at__gt=new_at, reserved_at__lt=ends_at,
            ).exclude(id=reservation.id).exists():
                raise ReservationAlreadyBookedException()
            tables = self._tables_after_change(
                reservation, new_at, ends_at, guests, current=current, wanted=wanted
            )

            previous, previous_guests = reservation.reserved_at, reservation.party_size
            fields = {"reserved_at": new_at, "party_size": guests, "notes": notes}
            if new_at != previous:
                # A reminder for the old time no longer applies.
                fields["reminder_sent_at"] = None
            self.dal.update_reservation_fields(reservation, **fields)
            if tables is not None:
                reservation.tables.set(tables)
            self._schedule_changed(reservation)
            if guests == previous_guests and (tables is None or [t.id for t in tables] == current):
                notification_events.reservation_moved_by_customer(reservation, previous=previous)
            else:
                notification_events.reservation_changed_by_customer(reservation, previous=previous)

        return self.dal.get_by_id(reservation.id)

    def _tables_after_change(self, reservation, start, end, guests, *, current, wanted):
        """The tables a changed reservation holds, or None for no change (a
        branch not booked by table)."""
        book = TableBook(reservation.branch, start, end, exclude_id=reservation.id)
        if not book.enabled:
            if wanted is not None:
                raise ReservationTableUnavailableException()
            return None
        if wanted is None and current and book.all_free(current, start, end):
            held = [book.by_id[tid] for tid in current if tid in book.by_id]
            # Staff's joined tables stay while they still seat everybody.
            if len(held) == len(current) and (
                (len(held) == 1 and suits(held[0], guests)) or (len(held) > 1 and sum(t.seats for t in held) >= guests)
            ):
                return held
        return [self._pick(book, start, end, guests, prefer=wanted)]

    @staticmethod
    def _pick(book: TableBook, start, end, guests, *, prefer=None) -> Table:
        table = book.pick(start, end, guests, prefer=prefer)
        if table is None:
            raise ReservationTableUnavailableException() if prefer is not None else ReservationTimeUnavailableException()
        return table

    def _table_for(self, branch, start, end, guests, *, prefer=None) -> Table | None:
        """The table a new booking gets; None in a branch not booked by table."""
        book = TableBook(branch, start, end)
        if not book.enabled:
            if prefer is not None:
                raise ReservationTableUnavailableException()
            return None
        return self._pick(book, start, end, guests, prefer=prefer)

    def get_available_tables(self, *, branch_id: UUID, day, at: time, party_size: int) -> list[Table]:
        """The tables guests may choose for a free time, best first; empty in a
        branch not booked by table or when the time is not free. Public."""
        branch = self.dal.get_active_branch(branch_id)
        if branch is None:
            raise BranchNotFoundException()
        if not branch.reservations_enabled:
            raise ReservationsDisabledException()
        return self._free_tables(branch, day, at, party_size)

    def _own_open_reservation(self, customer, reservation_id: UUID) -> Reservation:
        reservation = self.dal.get_by_id(reservation_id)
        if reservation is None or reservation.customer_id != customer.id:
            raise ReservationNotFoundException()
        if not self.can_change(reservation):
            raise ReservationNotMovableException()
        if not reservation.branch.reservations_enabled:
            raise ReservationsDisabledException()
        return reservation

    def get_change_slots(self, *, customer, reservation_id: UUID, day, party_size: int) -> list[dict]:
        """Every time of ``day`` with its SlotStatus for the customer's own
        reservation, which does not block itself."""
        reservation = self._own_open_reservation(customer, reservation_id)
        slots = day_slots(reservation.branch, day, party_size=party_size, exclude_id=reservation.id)
        return [{"time": at.strftime("%H:%M"), "status": status} for at, status in slots]

    def get_change_tables(self, *, customer, reservation_id: UUID, day, at: time, party_size: int) -> list[Table]:
        """The tables the customer's own reservation could move to (its own
        included), best first."""
        reservation = self._own_open_reservation(customer, reservation_id)
        return self._free_tables(reservation.branch, day, at, party_size, own=reservation)

    @staticmethod
    def _free_tables(branch, day, at: time, guests: int, *, own: Reservation | None = None) -> list[Table]:
        start = datetime.combine(day, at.replace(second=0, microsecond=0), tzinfo=branch_zone(branch))
        rules = rules_for(branch)
        exclude_id = own.id if own is not None else None
        if start not in available_slots(branch, day, party_size=guests, rules=rules, exclude_id=exclude_id):
            return []
        end = start + timedelta(minutes=own.duration_minutes if own is not None else rules["duration_minutes"])
        return TableBook(branch, start, end, exclude_id=exclude_id).free(start, end, guests)

    # ── Console: the tables a reservation holds ─────────────────────────────

    def get_table_options(self, *, user, tenant_id: UUID, reservation_id: UUID) -> list[dict]:
        """Every table of the branch's floor plan, and whether it is free for
        this reservation's time (its own tables are)."""
        reservation = self.get_console_reservation(user=user, tenant_id=tenant_id, reservation_id=reservation_id)
        start, end = reservation.reserved_at, reservation.ends_at
        book = TableBook(reservation.branch, start, end, exclude_id=reservation.id)
        held = book.held_between(start, end)
        mine = {t.id for t in reservation.tables.all()}
        return [
            {
                "id": t.id,
                "code": t.code,
                "name": t.name,
                "kind": t.kind,
                "seats": t.seats,
                "min_party": t.min_party,
                "max_party": t.max_party,
                "bookable": t.bookable,
                "floor_id": t.floor_id,
                "floor_name": t.floor.name,
                "area_name": t.area.name if t.area_id else "",
                "suits": suits(t, reservation.party_size),
                "free": t.id not in held,
                "selected": t.id in mine,
            }
            for t in book.tables
        ]

    def set_tables(self, *, user, tenant_id: UUID, reservation_id: UUID, table_ids: list) -> Reservation:
        """Staff seat a reservation at these tables (several for a large
        party, ones not offered online too); none clears them. Every table
        must be free for its time."""
        with transaction.atomic():
            reservation = self.dal.get_for_update(reservation_id)
            if reservation is None or reservation.branch.tenant_id != tenant_id:
                raise ReservationNotFoundException()
            authorize_console_branch(
                user=user, tenant_id=tenant_id, branch_id=reservation.branch_id,
                permission_slugs=("reservations.manage",),
            )
            if reservation.status not in ACTIVE_STATUSES:
                raise ReservationNotAdjustableException()
            ids = set(table_ids)
            tables = list(Table.objects.filter(plan__branch_id=reservation.branch_id, id__in=ids))
            if len(tables) != len(ids):
                raise FloorTableNotFoundException()
            if ids == {t.id for t in reservation.tables.all()}:
                return self.dal.get_by_id(reservation.id)
            self.dal.lock_branch(reservation.branch_id)
            book = TableBook(reservation.branch, reservation.reserved_at, reservation.ends_at, exclude_id=reservation.id)
            if ids & book.held_between(reservation.reserved_at, reservation.ends_at):
                raise ReservationTableUnavailableException()
            reservation.tables.set(tables)
            self._schedule_changed(reservation)

        return self.dal.get_by_id(reservation.id)

    def seat_walk_in(
        self, *, user, tenant_id: UUID, branch_id: UUID, table_ids: list, party_size: int,
        guest_name: str = "", guest_phone: str = "", notes: str = "", customer=None,
    ) -> Reservation:
        """Guests who came in without a reservation, seated by staff at these
        tables now. They stay the branch's usual time, or until the tables'
        next reservation when that comes first (WALK_IN_SHORTEST at least)."""
        branch = authorize_console_branch(
            user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=("reservations.manage",),
        )
        ids = set(table_ids)
        with transaction.atomic():
            tables = list(Table.objects.filter(plan__branch_id=branch.id, id__in=ids))
            if not ids or len(tables) != len(ids):
                raise FloorTableNotFoundException()
            self.dal.lock_branch(branch.id)
            now = timezone.now()
            # Guests seated past their end are still there.
            if Reservation.objects.filter(
                branch=branch, status=ReservationStatus.SEATED, tables__in=ids
            ).exists():
                raise ReservationTableUnavailableException()
            longest = now + timedelta(minutes=rules_for(branch)["duration_minutes"])
            end = TableBook(branch, now, longest).free_until(ids, now, longest)
            minutes = int((end - now).total_seconds() // 60)
            if minutes < WALK_IN_SHORTEST:
                raise ReservationTableUnavailableException()
            reservation = self.dal.create_reservation(
                branch=branch, customer=customer, guest_name=guest_name.strip(), guest_phone=guest_phone.strip(),
                party_size=party_size, reserved_at=now, duration_minutes=minutes, notes=notes.strip(),
                status=ReservationStatus.SEATED, source=ReservationSource.WALK_IN,
            )
            reservation.tables.set(tables)
            self._schedule_changed(reservation)

        return self.dal.get_by_id(reservation.id)

    def update_reservation_status(
        self, *, user, reservation_id: UUID, new_status: str
    ) -> Reservation:
        with transaction.atomic():
            reservation = self.dal.get_for_update(reservation_id)
            if reservation is None:
                raise ReservationNotFoundException()

            authorize_console_branch(
                user=user,
                tenant_id=reservation.branch.tenant_id,
                branch_id=reservation.branch_id,
                permission_slugs=("reservations.manage",),
            )

            allowed = STATUS_TRANSITIONS.get(reservation.status, set())
            if new_status not in allowed:
                raise InvalidReservationStatusTransitionException(
                    f"Cannot move reservation from '{reservation.status}' to '{new_status}'."
                )

            self.dal.update_reservation_fields(reservation, status=new_status)
            self._schedule_changed(reservation)
            notification_events.reservation_status_changed(reservation, actor=user)

        return self.dal.get_by_id(reservation.id)

    def update_reservation_duration(self, *, user, reservation_id: UUID, minutes: int) -> Reservation:
        """Make one reservation shorter, or longer when the time after it is free."""
        with transaction.atomic():
            reservation = self.dal.get_for_update(reservation_id)
            if reservation is None:
                raise ReservationNotFoundException()
            authorize_console_branch(
                user=user, tenant_id=reservation.branch.tenant_id, branch_id=reservation.branch_id,
                permission_slugs=("reservations.manage",),
            )
            if reservation.status not in ACTIVE_STATUSES:
                raise ReservationNotAdjustableException()
            if minutes == reservation.duration_minutes:
                return reservation
            # The same lock bookings take, so the free time cannot be taken meanwhile.
            self.dal.lock_branch(reservation.branch_id)
            if minutes > reservation.duration_minutes and (
                reservation.reserved_at + timedelta(minutes=minutes) > longest_end(reservation)
            ):
                raise ReservationDurationUnavailableException()
            self.dal.update_reservation_fields(reservation, duration_minutes=minutes)
            self._schedule_changed(reservation)
            notification_events.reservation_duration_changed(reservation, actor=user)

        return self.dal.get_by_id(reservation.id)

    def authorize_rules(self, *, user, tenant_id: UUID, branch_id: UUID, edit: bool):
        """The branch, when ``user`` may see (or change) its reservation rules."""
        return authorize_console_branch(
            user=user, tenant_id=tenant_id, branch_id=branch_id,
            permission_slugs=("settings.manage", "branches.manage") if edit else RESERVATIONS_CONSOLE_PERMISSIONS,
        )

    def get_pending_reservation_count(
        self,
        *,
        user,
        tenant_id: UUID,
        branch_id: UUID,
    ) -> int:
        authorize_console_branch(
            user=user,
            tenant_id=tenant_id,
            branch_id=branch_id,
            permission_slugs=RESERVATIONS_CONSOLE_PERMISSIONS,
        )
        return self.dal.count_pending_for_branch(
            tenant_id=tenant_id,
            branch_id=branch_id,
        )

    @staticmethod
    def _schedule_changed(reservation: Reservation) -> None:
        # The customer's open pages (seated / completed send no notification).
        push_changes([reservation.customer_id], ["reservations"])
        schedule_console_event_on_commit(
            tenant_id=reservation.branch.tenant_id,
            branch_id=reservation.branch_id,
            event_type=RESERVATION_CHANGED,
            data={
                "tenant_id": str(reservation.branch.tenant_id),
                "branch_id": str(reservation.branch_id),
                "reservation_id": str(reservation.id),
                "status": reservation.status,
            },
        )
