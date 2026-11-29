import smtplib
import urllib.error

from celery import shared_task

# Temporary failures are retried a few times, a minute apart.
RETRY = {"autoretry_for": (RuntimeError, urllib.error.URLError, TimeoutError, ConnectionError, smtplib.SMTPException),
         "retry_backoff": 60, "max_retries": 3}


@shared_task(**RETRY)
def send_push(notification_id: str) -> int:
    from notifications.delivery import deliver_push

    return deliver_push(notification_id)


@shared_task(**RETRY)
def send_email(notification_id: str) -> bool:
    from notifications.delivery import deliver_email

    return deliver_email(notification_id)
