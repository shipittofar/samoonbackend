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


@shared_task
def fetch_city_area_task(area_id: int) -> dict:
    """Look up one city's border (queued when a branch gets a new city)."""
    from tenants.models import CityArea
    from tenants.services.city_areas import fetch_city_area

    area = CityArea.objects.filter(id=area_id).first()
    if area is None:
        return {"missing": True}
    return {"status": fetch_city_area(area).status}


@shared_task
def retry_city_areas() -> dict:
    """Daily: city borders still pending, or due another try after a failure."""
    from tenants.services.city_areas import retry_due_city_areas

    with single_run("city-areas", ttl=30 * 60) as mine:
        if not mine:
            return {"skipped": True}
        return {"fetched": retry_due_city_areas()}


@shared_task
def fill_branch_address_task(branch_id: str) -> dict:
    """One branch's street line in the other language (queued when its address or pin changes)."""
    from tenants.models import Branch
    from tenants.services.branch_address import fill_line, needs_line

    branch = Branch.objects.filter(pk=branch_id).first()
    if branch is None or not needs_line(branch):
        return {"skipped": True}
    return {"filled": fill_line(branch)}


@shared_task
def fill_branch_addresses() -> dict:
    """Daily: street lines still missing."""
    from tenants.services.branch_address import fill_due_lines

    with single_run("branch-addresses", ttl=30 * 60) as mine:
        if not mine:
            return {"skipped": True}
        return {"filled": fill_due_lines()}
