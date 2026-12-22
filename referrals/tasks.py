from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def release_referrals() -> dict:
    """Pay referrals whose hold is over and expire the ones that ran out of time."""
    from referrals.services import release_due

    with single_run("referrals-release", ttl=1800) as mine:
        return release_due() if mine else {"skipped": True}
