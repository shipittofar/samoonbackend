"""Scheduled reservation upkeep (run by Celery beat, see reservations/tasks.py).

* Reminders: the customer is reminded ``reminder_minutes`` before the
  reservation (branch rule, default 60, 0 = off). Each reservation gets at
  most one; one booked inside that window gets none (they just booked).
* Past reservations, so nothing stays "upcoming" forever:
    confirmed, never seated -> no_show, NO_SHOW_AFTER minutes after the start
    seated                  -> completed, when its end time has passed
    pending (never answered) -> cancelled at its start, customer told
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from notifications import events as notification_events
from reservations.models import Reservation, ReservationStatus
from reservations.services.rules import LIMITS, rules_for

logger = logging.getLogger(__name__)

NO_SHOW_AFTER = timedelta(minutes=30)
REMIND_STATUSES = (ReservationStatus.PENDING, ReservationStatus.CONFIRMED)
# Longest reminder a branch may set; bounds the query.
LONGEST_REMINDER = timedelta(minutes=LIMITS["reminder_minutes"][1])


def send_reminders(now=None) -> dict:
    now = now or timezone.now()
    candidates = (
        Reservation.objects.filter(
            status__in=REMIND_STATUSES,
            reminder_sent_at__isnull=True,
            customer__isnull=False,
            reserved_at__gt=now,
            reserved_at__lte=now + LONGEST_REMINDER,
        )
        .select_related("branch", "branch__tenant", "customer")
        .order_by("reserved_at")
    )
    lead_by_branch: dict = {}
    sent = skipped = 0
    for reservation in candidates.iterator():
        branch = reservation.branch
        if branch.id not in lead_by_branch:
            minutes = rules_for(branch).get("reminder_minutes") or 0
            lead_by_branch[branch.id] = timedelta(minutes=minutes) if minutes else None
        lead = lead_by_branch[branch.id]
        if lead is None:
            continue  # this branch sends no reminders
        due_at = reservation.reserved_at - lead
        if due_at > now:
            continue  # not yet
        with transaction.atomic():
            # Claim it first so two workers never remind twice.
            claimed = Reservation.objects.filter(
                pk=reservation.pk, reminder_sent_at__isnull=True, status__in=REMIND_STATUSES
            ).update(reminder_sent_at=now)
            if not claimed:
                continue
            if reservation.created_at >= due_at:
                skipped += 1  # booked inside the reminder window
                continue
            notification_events.reservation_reminder(reservation)
            sent += 1
    return {"sent": sent, "skipped": skipped}


def close_past(now=None) -> dict:
    now = now or timezone.now()
    counts = {"no_show": 0, "completed": 0, "cancelled": 0}
    plans = (
        (ReservationStatus.CONFIRMED, {"reserved_at__lte": now - NO_SHOW_AFTER}, ReservationStatus.NO_SHOW),
        (ReservationStatus.SEATED, {"ends_at__lte": now}, ReservationStatus.COMPLETED),
        (ReservationStatus.PENDING, {"reserved_at__lte": now}, ReservationStatus.CANCELLED),
    )
    for current, when, new in plans:
        ids = list(Reservation.objects.filter(status=current, **when).values_list("id", flat=True)[:500])
        for reservation_id in ids:
            if _move(reservation_id, current, new):
                counts[str(new)] += 1
    # Waitlists of days that are over.
    from reservations.services.waitlist import expire_past

    counts["waitlist_expired"] = expire_past(now)
    return counts


def _move(reservation_id, current, new) -> bool:
    from reservations.services.reservations_bll import ReservationsBusinessLogicLayer

    bll = ReservationsBusinessLogicLayer()
    with transaction.atomic():
        reservation = bll.dal.get_for_update(reservation_id)
        if reservation is None or reservation.status != current:
            return False  # someone changed it meanwhile
        bll.dal.update_reservation_fields(reservation, status=new)
        bll._schedule_changed(reservation)
        if new == ReservationStatus.CANCELLED:
            # "Your booking was cancelled" to the customer (no actor: the system).
            notification_events.reservation_status_changed(reservation)
    logger.info("reservation %s: %s -> %s (automatic)", reservation_id, current, new)
    return True
