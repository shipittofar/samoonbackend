from celery import shared_task

from analytics import stats
from core.utils.task_lock import single_run


@shared_task
def refresh_recent_stats() -> dict:
    """Hourly: count the last four days again (late status changes)."""
    with single_run("analytics-recent", ttl=30 * 60) as mine:
        if not mine:
            return {"skipped": True}
        return {"branches": stats.refresh_all(days_back=4)}


@shared_task
def refresh_month_stats() -> dict:
    """Nightly: count the last five weeks again (cancellations and refunds
    that came days later; branches that changed time zone)."""
    with single_run("analytics-month", ttl=2 * 60 * 60) as mine:
        if not mine:
            return {"skipped": True}
        return {"branches": stats.refresh_all(days_back=35)}


@shared_task
def refresh_order_day(order_id: str) -> dict:
    """An older order was refunded: count its day again."""
    from zoneinfo import ZoneInfo

    from orders.models import Order

    order = Order.objects.select_related("branch").filter(pk=order_id).first()
    if order is None:
        return {"days": 0}
    day = order.created_at.astimezone(ZoneInfo(stats.zone_name(order.branch))).date()
    return {"days": stats.refresh(order.branch, day, day)}
