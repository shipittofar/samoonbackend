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


@shared_task
def check_wallet_health() -> dict:
    """Daily ledger check (same as `manage.py wallet_check`); superusers are
    alerted when it finds a problem."""
    import logging

    from notifications import events as notification_events
    from wallet.services import health

    with single_run("wallet-health", ttl=1800) as mine:
        if not mine:
            return {"skipped": True}
        report = health()
        if not report["ok"]:
            logging.getLogger(__name__).error("wallet health check failed: %s", report["problems"][:10])
            notification_events.wallet_health_problem(report)
        return {"ok": report["ok"], "problems": len(report["problems"])}
