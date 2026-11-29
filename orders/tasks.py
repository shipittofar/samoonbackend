from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def handle_unaccepted_orders() -> dict:
    """Warn about, then cancel, orders nobody accepted (per-branch minutes)."""
    from orders.services.automation import handle_unaccepted

    with single_run("orders-unaccepted", ttl=300) as mine:
        return handle_unaccepted() if mine else {"skipped": True}
