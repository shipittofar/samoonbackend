from celery import shared_task

from core.utils.task_lock import single_run


@shared_task
def collect_server_status() -> dict:
    """The server status page's numbers, once a minute."""
    from monitoring.collector import collect

    with single_run("monitoring-collect", ttl=120) as mine:
        return collect() if mine else {"skipped": True}


@shared_task
def cleanup_server_status() -> dict:
    """Delete samples older than the page can show."""
    from monitoring.collector import cleanup

    with single_run("monitoring-cleanup", ttl=1800) as mine:
        return cleanup() if mine else {"skipped": True}
