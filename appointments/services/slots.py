"""Which times a service can be booked, and with whom.

A provider works its own weekly hours, or the branch's when it has none (a
branch with no hours at all: 12:00-22:00, as for table reservations). A time
is free for a provider when the whole service fits inside its hours and
overlaps none of its open appointments. Times step by the branch's
``slot_minutes`` from each opening, in the branch's own time zone.
"""
from __future__ import annotations

from datetime import date as date_type
from datetime import datetime, time, timedelta

from django.db.models import Count, Q
from django.utils import timezone

from appointments.models import ACTIVE_STATUSES, Appointment, BranchAppointmentSettings, Provider
from menu.services.item_kind import duration_of
from reservations.services.slots import _opening, branch_zone


def settings_for(branch) -> BranchAppointmentSettings:
    row = BranchAppointmentSettings.objects.filter(branch=branch).first()
    return row or BranchAppointmentSettings(branch=branch)


def providers_for(branch, service=None):
    """Active providers of the branch (that do ``service``), in display order."""
    qs = Provider.objects.filter(branch=branch, is_active=True)
    if service is not None:
        qs = qs.filter(Q(services=service) | Q(services__isnull=True)).distinct()
    return list(qs.prefetch_related("hours").order_by("sort_order", "name"))


def does_service(provider, service) -> bool:
    ids = {s.id for s in provider.services.all()}
    return not ids or service.id in ids


def _windows(provider, day: date_type, zone, branch_hours: dict) -> list[tuple[datetime, datetime]]:
    own = {row.day: row for row in provider.hours.all()}
    hours = own or branch_hours
    out = []
    # Yesterday too: hours may run past midnight into this day.
    for opening_day in (day - timedelta(days=1), day):
        window = _opening(opening_day, hours, zone)
        if window is not None:
            out.append(window)
    return out


def free_times(
    branch, service, day: date_type, *, provider=None, now=None, exclude_id=None
) -> dict[datetime, list]:
    """{start: [provider ids free then, in display order]} for one local day."""
    now = now or timezone.now()
    rules = settings_for(branch)
    zone = branch_zone(branch)
    if not 0 <= (day - now.astimezone(zone).date()).days <= rules.max_days_ahead:
        return {}
    providers = [provider] if provider is not None else providers_for(branch, service)
    if not providers:
        return {}
    length = timedelta(minutes=duration_of(service))
    step = timedelta(minutes=max(5, rules.slot_minutes))
    earliest = now + timedelta(minutes=rules.lead_minutes)
    day_start = datetime.combine(day, time.min, tzinfo=zone)
    day_end = day_start + timedelta(days=1)

    busy_qs = Appointment.objects.filter(
        provider__in=providers, status__in=ACTIVE_STATUSES, starts_at__lt=day_end + length, ends_at__gt=day_start
    )
    if exclude_id:
        busy_qs = busy_qs.exclude(id=exclude_id)
    busy: dict = {}
    for provider_id, start, end in busy_qs.values_list("provider_id", "starts_at", "ends_at"):
        busy.setdefault(provider_id, []).append((start, end))

    branch_hours = {row.day: row for row in branch.working_hours.all()}
    out: dict[datetime, list] = {}
    for p in providers:
        taken = busy.get(p.id, [])
        for start, end in _windows(p, day, zone, branch_hours):
            at = start
            while at + length <= end:
                if (
                    at.date() == day
                    and at >= earliest
                    and not any(s < at + length and e > at for s, e in taken)
                ):
                    out.setdefault(at, []).append(p.id)
                at += step
    return dict(sorted(out.items()))


def pick_provider(branch, candidates: list, start: datetime):
    """For "anyone": the free provider with the fewest open appointments that
    day (spreads the work), then display order."""
    if len(candidates) == 1:
        return candidates[0]
    zone = branch_zone(branch)
    day_start = datetime.combine(start.astimezone(zone).date(), time.min, tzinfo=zone)
    load = dict(
        Appointment.objects.filter(
            provider_id__in=candidates, status__in=ACTIVE_STATUSES,
            starts_at__gte=day_start, starts_at__lt=day_start + timedelta(days=1),
        ).values_list("provider_id").annotate(n=Count("id"))
    )
    return min(candidates, key=lambda pid: (load.get(pid, 0), candidates.index(pid)))
