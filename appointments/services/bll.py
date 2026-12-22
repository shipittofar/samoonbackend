"""Booking, changing and running appointments (see appointments/models.py)."""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from access.authorization.console_workspace import (
    RESERVATIONS_CONSOLE_PERMISSIONS,
    authorize_console_branch,
    user_has_console_permissions,
)
from appointments.models import (
    ACTIVE_STATUSES,
    Appointment,
    AppointmentStatus,
    BranchAppointmentSettings,
    Provider,
    ProviderHours,
)
from appointments.services.slots import does_service, free_times, pick_provider, providers_for, settings_for
from core.exceptions import (
    AppointmentAlreadyBookedException,
    AppointmentNotChangeableException,
    AppointmentNotFoundException,
    AppointmentProviderUnavailableException,
    AppointmentsDisabledException,
    AppointmentServiceUnavailableException,
    AppointmentTimeUnavailableException,
    BranchNotFoundException,
    InvalidAppointmentStatusTransitionException,
    PermissionDeniedException,
    ProviderNotFoundException,
)
from core.ws.publisher import schedule_console_event_on_commit
from menu.models import MenuItem
from menu.services.item_kind import BOOKABLE_KINDS, duration_of
from notifications import events as notification_events
from notifications.live import push_changes
from reservations.selectors import ReservationsDataAccessLayer
from reservations.services.slots import branch_zone

APPOINTMENT_CHANGED = "appointment.changed"
MANAGE = ("reservations.manage",)
SETUP = ("settings.manage", "branches.manage")

TRANSITIONS = {
    AppointmentStatus.PENDING: {AppointmentStatus.CONFIRMED, AppointmentStatus.CANCELLED},
    AppointmentStatus.CONFIRMED: {
        AppointmentStatus.ARRIVED, AppointmentStatus.COMPLETED, AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW,
    },
    AppointmentStatus.ARRIVED: {AppointmentStatus.COMPLETED, AppointmentStatus.CANCELLED},
    AppointmentStatus.COMPLETED: set(),
    AppointmentStatus.CANCELLED: set(),
    AppointmentStatus.NO_SHOW: set(),
}
CUSTOMER_CHANGEABLE = (AppointmentStatus.PENDING, AppointmentStatus.CONFIRMED)

_branches = ReservationsDataAccessLayer()


def _item_price(item) -> Decimal:
    price = Decimal(item.price or 0)
    discount = Decimal(item.discount or 0)
    return (price * (100 - discount) / 100).quantize(Decimal("0.01")) if discount else price


def _currency(branch) -> str:
    from currencies.services import base_code

    return (branch.currency or "") or base_code()


def _with_relations(qs):
    return qs.select_related("branch", "branch__tenant", "provider", "customer")


class AppointmentsService:
    # ── Public ───────────────────────────────────────────────────────────────

    def bookable_branch(self, branch_id: UUID):
        branch = _branches.get_active_branch(branch_id)
        if branch is None:
            raise BranchNotFoundException()
        return branch

    def catalog(self, *, branch_id: UUID) -> dict:
        """What a customer can book at a branch, and with whom."""
        branch = self.bookable_branch(branch_id)
        rules = settings_for(branch)
        providers = providers_for(branch) if rules.enabled else []
        services = (
            list(
                MenuItem.objects.filter(branch=branch, is_active=True, category__is_active=True, item_kind__in=BOOKABLE_KINDS)
                .select_related("category")
                .order_by("category__sort_order", "name")
            )
            if providers
            else []
        )
        links = {p.id: [s.id for s in p.services.all()] for p in providers}
        offered = {sid for ids in links.values() for sid in ids}
        everything = any(not ids for ids in links.values())
        services = [s for s in services if everything or s.id in offered]
        return {
            "enabled": bool(providers and services),
            "auto_confirm": rules.auto_confirm,
            "currency": _currency(branch),
            "services": services,
            "providers": providers,
            "links": links,
        }

    def _service(self, branch, service_id) -> MenuItem:
        item = MenuItem.objects.filter(
            id=service_id, branch=branch, is_active=True, category__is_active=True, item_kind__in=BOOKABLE_KINDS
        ).first()
        if item is None or not item.available:
            raise AppointmentServiceUnavailableException()
        return item

    def _provider(self, branch, provider_id, service) -> Provider:
        provider = (
            Provider.objects.filter(id=provider_id, branch=branch, is_active=True).prefetch_related("hours", "services").first()
        )
        if provider is None:
            raise ProviderNotFoundException()
        if not does_service(provider, service):
            raise AppointmentProviderUnavailableException()
        return provider

    def available_times(self, *, branch_id, service_id, day, provider_id=None, exclude_id=None) -> list[dict]:
        branch = self.bookable_branch(branch_id)
        if not settings_for(branch).enabled:
            raise AppointmentsDisabledException()
        service = self._service(branch, service_id)
        provider = self._provider(branch, provider_id, service) if provider_id else None
        times = free_times(branch, service, day, provider=provider, exclude_id=exclude_id)
        return [{"time": at.strftime("%H:%M"), "provider_ids": [str(p) for p in ids]} for at, ids in times.items()]

    # ── Customer ─────────────────────────────────────────────────────────────

    def create(self, *, customer, data: dict) -> Appointment:
        branch = self.bookable_branch(data["branch_id"])
        rules = settings_for(branch)
        if not rules.enabled:
            raise AppointmentsDisabledException()
        service = self._service(branch, data["service_id"])
        provider = self._provider(branch, data["provider_id"], service) if data.get("provider_id") else None
        zone = branch_zone(branch)
        start = datetime.combine(data["date"], data["time"], tzinfo=zone)
        length = timedelta(minutes=duration_of(service))

        with transaction.atomic():
            _branches.lock_branch(branch.id)
            free = free_times(branch, service, data["date"], provider=provider).get(start)
            if not free:
                raise AppointmentTimeUnavailableException()
            if Appointment.objects.filter(
                customer=customer, branch=branch, status__in=ACTIVE_STATUSES,
                starts_at__lt=start + length, ends_at__gt=start,
            ).exists():
                raise AppointmentAlreadyBookedException()
            chosen = provider.id if provider else pick_provider(branch, free, start)
            appointment = Appointment.objects.create(
                branch=branch,
                provider_id=chosen,
                service=service,
                service_name=service.name,
                price=_item_price(service),
                currency=_currency(branch),
                duration_minutes=duration_of(service),
                starts_at=start,
                customer=customer,
                guest_name=data["guest_name"],
                guest_phone=data["guest_phone"],
                notes=data.get("notes", ""),
                status=AppointmentStatus.CONFIRMED if rules.auto_confirm else AppointmentStatus.PENDING,
            )
            self._changed(appointment)
            notification_events.appointment_created(appointment)
        return self.get(appointment.id)

    def get(self, appointment_id) -> Appointment:
        row = _with_relations(Appointment.objects.filter(id=appointment_id)).first()
        if row is None:
            raise AppointmentNotFoundException()
        return row

    def list_for_customer(self, *, customer):
        return _with_relations(Appointment.objects.filter(customer=customer)).order_by("-starts_at")

    def _own_for_update(self, customer, appointment_id) -> Appointment:
        row = Appointment.objects.select_for_update().filter(id=appointment_id).first()
        if row is None or row.customer_id != customer.id:
            raise AppointmentNotFoundException()
        return row

    def cancel(self, *, customer, appointment_id) -> Appointment:
        with transaction.atomic():
            row = self._own_for_update(customer, appointment_id)
            if row.status == AppointmentStatus.CANCELLED:
                return self.get(row.id)
            if row.status not in CUSTOMER_CHANGEABLE:
                raise AppointmentNotChangeableException()
            row.status = AppointmentStatus.CANCELLED
            row.save(update_fields=["status", "updated_at"])
            self._changed(row)
            notification_events.appointment_status_changed(row, actor=customer)
        return self.get(row.id)

    def reschedule(self, *, customer, appointment_id, at: time, day=None) -> Appointment:
        """Another free time with the same person (e.g. running late)."""
        with transaction.atomic():
            row = self._own_for_update(customer, appointment_id)
            if row.status not in CUSTOMER_CHANGEABLE or row.starts_at <= timezone.now():
                raise AppointmentNotChangeableException()
            branch = self.bookable_branch(row.branch_id)
            zone = branch_zone(branch)
            day = day or row.starts_at.astimezone(zone).date()
            start = datetime.combine(day, at, tzinfo=zone)
            if start == row.starts_at:
                return self.get(row.id)
            _branches.lock_branch(branch.id)
            provider = Provider.objects.prefetch_related("hours").get(id=row.provider_id)
            service = row.service or MenuItem(attributes={"duration_minutes": row.duration_minutes})
            if not free_times(branch, service, day, provider=provider, exclude_id=row.id).get(start):
                raise AppointmentTimeUnavailableException()
            if Appointment.objects.filter(
                customer=customer, branch=branch, status__in=ACTIVE_STATUSES,
                starts_at__lt=start + timedelta(minutes=row.duration_minutes), ends_at__gt=start,
            ).exclude(id=row.id).exists():
                raise AppointmentAlreadyBookedException()
            previous = row.starts_at
            row.starts_at = start
            row.reminder_sent_at = None
            row.save(update_fields=["starts_at", "reminder_sent_at", "updated_at"])
            self._changed(row)
            notification_events.appointment_moved_by_customer(row, previous=previous)
        return self.get(row.id)

    # ── Console ──────────────────────────────────────────────────────────────

    def _viewable_branches(self, *, user, tenant_id, branch_id=None) -> list:
        if branch_id is not None:
            return [authorize_console_branch(
                user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=RESERVATIONS_CONSOLE_PERMISSIONS,
            )]
        branches = [
            b for b in _branches.branches_of_tenant(tenant_id)
            if user_has_console_permissions(
                user=user, tenant_id=tenant_id, branch_id=b.id, permission_slugs=RESERVATIONS_CONSOLE_PERMISSIONS
            )
        ]
        if not branches:
            raise PermissionDeniedException()
        return branches

    def _own_scope(self, *, user, branches) -> tuple[list, set]:
        """The providers linked to ``user``'s staff account, and the branches where
        that person sees only their own appointments: linked there and not
        allowed to manage reservations there (owners and managers see all)."""
        rows = list(
            Provider.objects.filter(staff_user=user, branch_id__in=[b.id for b in branches]).values_list("id", "branch_id")
        )
        linked = {branch for _, branch in rows}
        restricted = {
            b.id for b in branches
            if b.id in linked and not user_has_console_permissions(
                user=user, tenant_id=b.tenant_id, branch_id=b.id, permission_slugs=MANAGE
            )
        }
        return [pid for pid, _ in rows], restricted

    def console_list(self, *, user, tenant_id, branch_id=None, day=None, provider_id=None, status="", mine=False):
        """Returns (rows, counts by status, scope); scope says whose rows these are."""
        branches = self._viewable_branches(user=user, tenant_id=tenant_id, branch_id=branch_id)
        qs = _with_relations(Appointment.objects.filter(branch_id__in=[b.id for b in branches]))
        my_providers, restricted = self._own_scope(user=user, branches=branches)
        if mine:
            qs = qs.filter(provider_id__in=my_providers)
        elif restricted:
            qs = qs.filter(~Q(branch_id__in=restricted) | Q(provider_id__in=my_providers))
        if day is not None:
            on_day = Q()
            for branch in branches:
                zone = branch_zone(branch)
                start = datetime.combine(day, time.min, tzinfo=zone)
                on_day |= Q(branch_id=branch.id, starts_at__gte=start, starts_at__lt=start + timedelta(days=1))
            qs = qs.filter(on_day)
        if provider_id:
            qs = qs.filter(provider_id=provider_id)
        counts = dict(qs.order_by().values_list("status").annotate(n=Count("id")))
        if status:
            qs = qs.filter(status=status)
        scope = {"my_provider_ids": [str(p) for p in my_providers], "own_only": bool(restricted)}
        return qs.order_by("starts_at"), counts, scope

    def console_get(self, *, user, tenant_id, appointment_id) -> Appointment:
        row = self.get(appointment_id)
        if row.branch.tenant_id != tenant_id:
            raise AppointmentNotFoundException()
        branch = authorize_console_branch(
            user=user, tenant_id=tenant_id, branch_id=row.branch_id, permission_slugs=RESERVATIONS_CONSOLE_PERMISSIONS
        )
        my_providers, restricted = self._own_scope(user=user, branches=[branch])
        if restricted and row.provider_id not in my_providers:
            raise AppointmentNotFoundException()
        return row

    def set_status(self, *, user, appointment_id, status: str) -> Appointment:
        with transaction.atomic():
            row = Appointment.objects.select_for_update().select_related("branch").filter(id=appointment_id).first()
            if row is None:
                raise AppointmentNotFoundException()
            authorize_console_branch(
                user=user, tenant_id=row.branch.tenant_id, branch_id=row.branch_id, permission_slugs=MANAGE
            )
            self._move(row, status, actor=user)
        return self.get(row.id)

    def _move(self, row: Appointment, status: str, *, actor=None) -> None:
        """Caller holds a lock on ``row``."""
        if status not in TRANSITIONS.get(row.status, set()):
            raise InvalidAppointmentStatusTransitionException(
                f"Cannot move appointment from '{row.status}' to '{status}'."
            )
        row.status = status
        row.save(update_fields=["status", "updated_at"])
        if status == AppointmentStatus.COMPLETED:
            from loyalty.services import on_appointment_done as loyalty_appointment_done
            from referrals.services import on_appointment_done as referral_appointment_done
            from settlement.services import on_appointment_done

            on_appointment_done(row)
            loyalty_appointment_done(row)
            referral_appointment_done(row)
        self._changed(row)
        notification_events.appointment_status_changed(row, actor=actor)

    # ── Console setup: providers and switches ────────────────────────────────

    def setup_branch(self, *, user, tenant_id, branch_id, edit: bool):
        return authorize_console_branch(
            user=user, tenant_id=tenant_id, branch_id=branch_id,
            permission_slugs=SETUP if edit else RESERVATIONS_CONSOLE_PERMISSIONS,
        )

    def providers(self, branch):
        return list(
            Provider.objects.filter(branch=branch).prefetch_related("hours", "services").order_by("sort_order", "name")
        )

    @staticmethod
    def _staff_of(branch, user_id):
        """Only someone on this business's staff can be linked to a provider."""
        if not user_id:
            return None
        from access.models import StaffMembership, StaffMembershipStatus

        on_staff = StaffMembership.objects.filter(
            tenant_id=branch.tenant_id, user_id=user_id,
            status__in=[StaffMembershipStatus.ACTIVE, StaffMembershipStatus.PENDING],
        ).exists()
        if not on_staff:
            raise ValidationError({"staff_user_id": ["Pick someone on this business's staff."]})
        return user_id

    def save_provider(self, branch, data: dict, provider: Provider | None = None) -> Provider:
        services = None
        if "service_ids" in data:
            ids = set(data["service_ids"])
            services = list(MenuItem.objects.filter(id__in=ids, branch=branch, item_kind__in=BOOKABLE_KINDS))
            if len(services) != len(ids):
                raise AppointmentServiceUnavailableException()
        with transaction.atomic():
            provider = provider or Provider(branch=branch)
            for field in ("name", "title", "is_active", "sort_order"):
                if field in data:
                    setattr(provider, field, data[field])
            if "staff_user_id" in data:
                provider.staff_user_id = self._staff_of(branch, data["staff_user_id"])
            provider.save()
            if services is not None:
                provider.services.set(services)
            if "hours" in data:
                provider.hours.all().delete()
                ProviderHours.objects.bulk_create(
                    ProviderHours(provider=provider, **row) for row in data["hours"]
                )
        return Provider.objects.prefetch_related("hours", "services").get(id=provider.id)

    def get_provider(self, branch, provider_id) -> Provider:
        provider = Provider.objects.filter(id=provider_id, branch=branch).first()
        if provider is None:
            raise ProviderNotFoundException()
        return provider

    def remove_provider(self, branch, provider_id) -> Provider | None:
        """Deleted when it never had an appointment; otherwise switched off."""
        provider = self.get_provider(branch, provider_id)
        if provider.appointments.exists():
            provider.is_active = False
            provider.save(update_fields=["is_active", "updated_at"])
            return provider
        provider.delete()
        return None

    def save_settings(self, branch, data: dict) -> BranchAppointmentSettings:
        row, _ = BranchAppointmentSettings.objects.get_or_create(branch=branch)
        for field, value in data.items():
            setattr(row, field, value)
        row.save()
        return row

    @staticmethod
    def _changed(row: Appointment) -> None:
        push_changes([row.customer_id], ["appointments"])
        schedule_console_event_on_commit(
            tenant_id=row.branch.tenant_id,
            branch_id=row.branch_id,
            event_type=APPOINTMENT_CHANGED,
            data={
                "tenant_id": str(row.branch.tenant_id),
                "branch_id": str(row.branch_id),
                "appointment_id": str(row.id),
                "status": row.status,
            },
        )
