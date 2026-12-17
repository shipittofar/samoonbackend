from celery import shared_task

from core.utils.task_lock import single_run
from tenants.services import discover_facts


@shared_task
def refresh_discover_facts() -> dict:
    """Hourly: tags, price level, popular, featured and new for Discover."""
    with single_run("discover-facts", ttl=30 * 60) as mine:
        if not mine:
            return {"skipped": True}
        return {"businesses": len(discover_facts.refresh())}
