from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def send_appointment_reminders() -> dict:
    """Remind customers before their appointment (branch switch, default 1 hour)."""
    from appointments.services.automation import send_reminders

    with single_run("appointment-reminders", ttl=300) as mine:
        return send_reminders() if mine else {"skipped": True}


@shared_task
def close_past_appointments() -> dict:
    """No-show / completed / cancelled for appointments whose time has passed."""
    from appointments.services.automation import close_past

    with single_run("appointment-close-past", ttl=600) as mine:
        return close_past() if mine else {"skipped": True}
