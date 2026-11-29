from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def expire_stale_topups() -> dict:
    """Mark gateway top-ups nobody finished as expired (after the time set in
    the platform panel). Before this ran on a schedule, it only happened when
    a superuser opened the top-ups page."""
    from wallet.topups import expire_stale

    with single_run("wallet-expire-topups", ttl=300) as mine:
        if not mine:
            return {"skipped": True}
        return {"expired": expire_stale()}
