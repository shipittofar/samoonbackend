import smtplib

from celery import shared_task


@shared_task(autoretry_for=(smtplib.SMTPException, ConnectionError, TimeoutError), retry_backoff=30, max_retries=3)
def send_code_email_task(email: str, code: str, otp_type: str, minutes: int) -> None:
    from accounts.services.code_delivery import send_code_email

    send_code_email(email, code, otp_type, minutes)
