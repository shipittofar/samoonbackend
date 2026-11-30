"""Daily housekeeping (Celery beat, see core/tasks.py).

Rows that are no longer needed are deleted in small batches so a busy table
is never locked for long:

* OTP codes older than OTP_KEEP. Nothing reads a code after 15 minutes (the
  request rate window and the sign-up window), so a day leaves room to look
  into a login problem.
* Notifications, by how the user left them:
    deleted by the user        after NOTIFICATION_KEEP["deleted"]
    read or archived           after NOTIFICATION_KEEP["read"]
    still unread               after NOTIFICATION_KEEP["unread"]
* Push devices not seen for DEVICE_KEEP (Firebase drops such tokens anyway).
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.utils import timezone

logger = logging.getLogger(__name__)

OTP_KEEP = timedelta(days=1)
NOTIFICATION_KEEP = {
    "deleted": timedelta(days=7),
    "read": timedelta(days=90),
    "unread": timedelta(days=180),
}
DEVICE_KEEP = timedelta(days=180)
BATCH = 2000


def _delete_in_batches(queryset) -> int:
    total = 0
    model = queryset.model
    while True:
        ids = list(queryset.values_list("pk", flat=True)[:BATCH])
        if not ids:
            return total
        deleted, _ = model.objects.filter(pk__in=ids).delete()
        total += deleted


def cleanup(now=None) -> dict:
    from accounts.models import OTPCode
    from notifications.models import Notification, NotificationStatus, PushDevice

    now = now or timezone.now()
    result = {
        "otp_codes": _delete_in_batches(OTPCode.objects.filter(created_at__lt=now - OTP_KEEP)),
        "notifications_deleted": _delete_in_batches(
            Notification.objects.filter(status=NotificationStatus.DELETED, created_at__lt=now - NOTIFICATION_KEEP["deleted"])
        ),
        "notifications_read": _delete_in_batches(
            Notification.objects.filter(
                status__in=[NotificationStatus.READ, NotificationStatus.ARCHIVED],
                created_at__lt=now - NOTIFICATION_KEEP["read"],
            )
        ),
        "notifications_unread": _delete_in_batches(
            Notification.objects.filter(status=NotificationStatus.UNREAD, created_at__lt=now - NOTIFICATION_KEEP["unread"])
        ),
        "push_devices": _delete_in_batches(PushDevice.objects.filter(last_seen_at__lt=now - DEVICE_KEEP)),
    }
    logger.info("daily cleanup: %s", result)
    return result
