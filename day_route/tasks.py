from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def send_route_alerts() -> dict:
    """Every minute: "time to go" and "you may be late" for customers on a
    day route; routes past their day are deleted."""
    from day_route.services import send_route_alerts as run

    with single_run("day-route-alerts", ttl=55) as mine:
        return run() if mine else {"skipped": True}
