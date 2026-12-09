from celery import shared_task

from core.utils.task_lock import single_run


@shared_task(bind=True, max_retries=None, acks_late=True)
def read_menu_import(self, import_id: str) -> str:
    """Read a queued menu scan with AI (heavy queue: one call can take minutes)."""
    from menu.services.menu_import import service

    attempt = self.request.retries or 0
    try:
        return service.read(import_id, last_try=attempt >= service.WAIT_FOR_PHOTOS)
    except service.PhotosNotReady:
        raise self.retry(countdown=5)


@shared_task
def recover_stuck_menu_imports() -> dict:
    """Scans stuck in "reading" (a worker died mid-call) fail as the
    platform's fault, which refunds a prepaid scan and lets it be retried."""
    from menu.services.menu_import import service

    with single_run("menu-imports-recover", ttl=600) as mine:
        return {"recovered": service.recover_stuck()} if mine else {"skipped": True}
