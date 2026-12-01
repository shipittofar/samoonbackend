import secrets
from datetime import timedelta
from django.utils import timezone
from accounts.models import OTPCode
from accounts.selectors import UserDataAccessLayer
from core.exceptions import (
    OTPInvalidException,
    OTPExpiredException,
    OTPAlreadyUsedException,
    OTPRequestLimitExceededException,
)

user_dal = UserDataAccessLayer()


class OTPBusinessLogiclayer:

    OTP_LENGTH = 6
    OTP_EXPIRY_MINUTES = 2
    # Email can take a minute to arrive (or an admin reads the code when no
    # email service is set up), so email codes live longer.
    EMAIL_OTP_EXPIRY_MINUTES = 10
    MAX_ATTEMPTS = OTPCode.MAX_ATTEMPTS

    RATE_LIMIT_WINDOW_MINUTES = 15
    RATE_LIMIT_MAX_REQUESTS = 3

    @classmethod
    def generate(cls, identifier: str, otp_type: str) -> OTPCode:
        window_start = timezone.now() - timedelta(minutes=cls.RATE_LIMIT_WINDOW_MINUTES)
        recent_requests = user_dal.count_recent_otp_requests(identifier, since=window_start)
        if recent_requests >= cls.RATE_LIMIT_MAX_REQUESTS:
            raise OTPRequestLimitExceededException()

        OTPCode.objects.filter(
            identifier=identifier,
            otp_type=otp_type,
            is_used=False,
        ).update(is_used=True)

        code = cls._generate_code()
        minutes = cls.expiry_minutes(identifier)
        expires_at = timezone.now() + timedelta(minutes=minutes)

        otp = OTPCode.objects.create(
            identifier=identifier,
            otp_type=otp_type,
            code=code,
            expires_at=expires_at,
        )
        # Email it when SMTP is set up; otherwise it stays readable in Django
        # admin (OTP codes). The caller can tell which via otp.delivery.
        from accounts.services.code_delivery import deliver_code

        otp.delivery = deliver_code(identifier, code, otp_type, minutes)
        return otp

    @classmethod
    def expiry_minutes(cls, identifier: str) -> int:
        return cls.EMAIL_OTP_EXPIRY_MINUTES if "@" in (identifier or "") else cls.OTP_EXPIRY_MINUTES

    @classmethod
    def verify(
        cls,
        identifier: str,
        code: str,
        otp_type: str,
        *,
        commit_success: bool = True,
    ) -> OTPCode:
        otp = user_dal.get_latest_active_otp(identifier, otp_type=otp_type)

        if otp is None:
            raise OTPInvalidException()

        if otp.is_used:
            raise OTPAlreadyUsedException()

        if otp.is_expired():
            raise OTPExpiredException()

        if not otp.has_attempts_left():
            otp.is_used = True
            otp.save(update_fields=["is_used"])
            raise OTPExpiredException()

        if otp.code != code:
            otp.attempts += 1
            attempts_exhausted = not otp.has_attempts_left()
            if attempts_exhausted:
                otp.is_used = True
                otp.save(update_fields=["attempts", "is_used"])
                raise OTPExpiredException()

            otp.save(update_fields=["attempts"])
            raise OTPInvalidException()

        otp.is_used = True
        otp.verified_at = timezone.now()
        if commit_success:
            otp.save(update_fields=["is_used", "verified_at"])
        return otp

    @classmethod
    def _generate_code(cls) -> str:
        lower_bound = 10 ** (cls.OTP_LENGTH - 1)
        upper_bound = (10 ** cls.OTP_LENGTH) - 1
        return str(secrets.randbelow(upper_bound - lower_bound + 1) + lower_bound)
