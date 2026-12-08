"""Scheduled appointment upkeep (Celery beat, see appointments/tasks.py).

* Reminders ``reminder_minutes`` before the start (branch switch, default 60,
  0 = off); at most one each; none for one booked inside that window.
* Past appointments, so nothing stays "upcoming" forever:
    confirmed, never arrived  -> no_show, NO_SHOW_AFTER after the start
    arrived                   -> completed at its end (commission charged)
    pending (never answered)  -> cancelled at its start, customer told
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from appointments.models import Appointment, AppointmentStatus, BranchAppointmentSettings
from notifications import events as notification_events

logger = logging.getLogger(__name__)

NO_SHOW_AFTER = timedelta(minutes=30)
REMIND_STATUSES = (AppointmentStatus.PENDING, AppointmentStatus.CONFIRMED)
LONGEST_REMINDER = timedelta(hours=24)


def send_reminders(now=None) -> dict:
    now = now or timezone.now()
    candidates = (
        Appointment.objects.filter(
            status__in=REMIND_STATUSES, reminder_sent_at__isnull=True, customer__isnull=False,
            starts_at__gt=now, starts_at__lte=now + LONGEST_REMINDER,
        )
        .select_related("branch", "branch__tenant", "customer", "provider")
        .order_by("starts_at")
    )
    lead_by_branch: dict = {}
    sent = skipped = 0
    for row in candidates.iterator():
        if row.branch_id not in lead_by_branch:
            minutes = (
                BranchAppointmentSettings.objects.filter(branch_id=row.branch_id)
                .values_list("reminder_minutes", flat=True).first()
            )
            minutes = 60 if minutes is None else minutes
            lead_by_branch[row.branch_id] = timedelta(minutes=min(minutes, 24 * 60)) if minutes else None
        lead = lead_by_branch[row.branch_id]
        if lead is None or row.starts_at - lead > now:
            continue
        with transaction.atomic():
            claimed = Appointment.objects.filter(
                pk=row.pk, reminder_sent_at__isnull=True, status__in=REMIND_STATUSES
            ).update(reminder_sent_at=now)
            if not claimed:
                continue
            if row.created_at >= row.starts_at - lead:
                skipped += 1
                continue
            notification_events.appointment_reminder(row)
            sent += 1
    return {"sent": sent, "skipped": skipped}


def close_past(now=None) -> dict:
    from appointments.services.bll import AppointmentsService

    now = now or timezone.now()
    counts = {"no_show": 0, "completed": 0, "cancelled": 0}
    plans = (
        (AppointmentStatus.CONFIRMED, {"starts_at__lte": now - NO_SHOW_AFTER}, AppointmentStatus.NO_SHOW),
        (AppointmentStatus.ARRIVED, {"ends_at__lte": now}, AppointmentStatus.COMPLETED),
        (AppointmentStatus.PENDING, {"starts_at__lte": now}, AppointmentStatus.CANCELLED),
    )
    service = AppointmentsService()
    for current, when, new in plans:
        for pk in list(Appointment.objects.filter(status=current, **when).values_list("id", flat=True)[:500]):
            try:
                with transaction.atomic():
                    row = Appointment.objects.select_for_update().select_related("branch").get(pk=pk)
                    if row.status != current:
                        continue
                    service._move(row, new)
                    counts[str(new)] += 1
            except Exception:
                logger.exception("Could not close appointment %s", pk)
    return counts
