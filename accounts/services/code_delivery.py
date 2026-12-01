"""Getting a one-time code to the person.

Email codes are sent by email when the server has SMTP set up (EMAIL_HOST in
the backend .env). Without it — and for phone codes until an SMS provider is
connected — the code is only stored, and an administrator reads it in Django
admin -> Accounts -> OTP codes, as before. The caller learns which happened
("email" or "admin") so the page can say so honestly.
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)

EMAIL = "email"
ADMIN = "admin"

SUBJECTS = {
    "verify-email": "کد تأیید ایمیل — Email verification code",
    "login-signup": "کد ورود — Sign-in code",
    "forget-password": "کد بازیابی رمز — Password reset code",
}


def email_configured() -> bool:
    return bool(getattr(settings, "EMAIL_HOST", ""))


def send_code_email(email: str, code: str, otp_type: str, minutes: int) -> None:
    send_mail(
        subject=SUBJECTS.get(otp_type, "کد یک‌بارمصرف — One-time code"),
        message=(
            f"کد شما: {code}\n"
            f"این کد تا {minutes} دقیقه معتبر است. اگر شما درخواست نداده‌اید، این ایمیل را نادیده بگیرید.\n\n"
            f"Your code: {code}\n"
            f"It is valid for {minutes} minutes. If you did not ask for it, ignore this email.\n"
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[email],
        fail_silently=False,
    )


def deliver_code(identifier: str, code: str, otp_type: str, minutes: int) -> str:
    """Send the code if a channel is set up; returns "email" or "admin"."""
    if "@" not in identifier or not email_configured():
        return ADMIN
    try:
        from accounts.tasks import send_code_email_task

        send_code_email_task.delay(identifier, code, otp_type, minutes)
    except Exception:  # noqa: BLE001 — queue unreachable: send now instead
        logger.warning("could not queue the code email; sending it directly", exc_info=True)
        try:
            send_code_email(identifier, code, otp_type, minutes)
        except Exception:  # noqa: BLE001 — SMTP down: the code is still in admin
            logger.exception("could not send the code email")
            return ADMIN
    return EMAIL
