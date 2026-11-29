from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def send_reservation_reminders() -> dict:
    """Remind customers before their reservation (branch rule, default 1 hour)."""
    from reservations.services.automation import send_reminders

    with single_run("reservation-reminders", ttl=300) as mine:
        return send_reminders() if mine else {"skipped": True}


@shared_task
def close_past_reservations() -> dict:
    """No-show / completed / cancelled for reservations whose time has passed."""
    from reservations.services.automation import close_past

    with single_run("reservation-close-past", ttl=600) as mine:
        return close_past() if mine else {"skipped": True}
