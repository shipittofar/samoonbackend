from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def expire_idle_points() -> dict:
    """Points of members idle too long run out (only where the business turned it on)."""
    from loyalty.services import expire_idle

    with single_run("loyalty-expire", ttl=3600) as mine:
        return {"expired": expire_idle()} if mine else {"skipped": True}
