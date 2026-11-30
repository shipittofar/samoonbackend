from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def daily_cleanup() -> dict:
    """Delete old OTP codes, old notifications and push devices not seen for long."""
    from core.maintenance import cleanup

    with single_run("daily-cleanup", ttl=3600) as mine:
        return cleanup() if mine else {"skipped": True}
