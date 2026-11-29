from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def run_settlement() -> dict:
    """Release finished hold periods; create weekly payout requests when the
    platform panel has them turned on."""
    from settlement.services import run_scheduled

    with single_run("settlement-run", ttl=900) as mine:
        if not mine:
            return {"skipped": True}
        return run_scheduled()
