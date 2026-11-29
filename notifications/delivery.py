"""Push and email copies of notifications.

A notification is always stored and sent live over the websocket (in-app).
On top of that, when its type lists the channel (catalog ``channels``) and the
recipient has not turned the channel off for that category, a Celery task
sends it as a push (every registered device, in the device's language) and/or
an email. A broker or provider outage never breaks the request that created
the notification.
"""
from __future__ import annotations

import logging

from django.conf import settings

from notifications import catalog

logger = logging.getLogger(__name__)

OPTIONAL_CHANNELS = ("push", "email")


def _default_channels(category: str) -> dict:
    from notifications.api import DEFAULT_PREFS

    return (DEFAULT_PREFS.get(category) or ({"push": True, "email": False}, "normal"))[0]


def channel_on(user_id, *, tenant_id, category: str, channel: str) -> bool:
    from notifications.models import NotificationPreference

    pref = NotificationPreference.objects.filter(user_id=user_id, tenant_id=tenant_id, category=category).first()
    if pref is not None:
        if not pref.enabled:
            return False
        if channel in (pref.channels or {}):
            return bool(pref.channels[channel])
    return bool(_default_channels(category).get(channel, False))


def channels_for(notification) -> list[str]:
    spec = catalog.TYPES.get(notification.type)
    if spec is None:
        return []
    return [
        ch for ch in OPTIONAL_CHANNELS
        if ch in spec.channels
        and channel_on(notification.recipient_id, tenant_id=notification.tenant_id,
                       category=notification.category, channel=ch)
    ]


def schedule(notifications) -> None:
    """Queue push/email for freshly created notifications."""
    from notifications import tasks

    for notification in notifications:
        try:
            wanted = channels_for(notification)
            if "push" in wanted:
                tasks.send_push.delay(str(notification.id))
            if "email" in wanted:
                tasks.send_email.delay(str(notification.id))
        except Exception:  # noqa: BLE001 — never fail the caller over delivery
            logger.exception("could not queue delivery for notification %s", notification.id)


def _link(notification) -> str:
    href = notification.link_href or ""
    if href.startswith("/"):
        return settings.PUBLIC_SITE_URL + href
    return href or settings.PUBLIC_SITE_URL


# ── Push ─────────────────────────────────────────────────────────────────────


def deliver_push(notification_id) -> int:
    from notifications import push
    from notifications.models import Notification, PushDevice

    notification = Notification.objects.filter(pk=notification_id).first()
    if notification is None or not push.is_configured():
        return 0
    sent = 0
    for device in PushDevice.objects.filter(user_id=notification.recipient_id):
        title, body = catalog.render(notification.type, notification.data, device.language)
        if push.send_to_device(
            device, title=title, body=body, url=_link(notification),
            data={"type": notification.type, "id": str(notification.id)},
            urgent=notification.priority in ("high", "urgent"),
        ):
            sent += 1
    return sent


# ── Email ────────────────────────────────────────────────────────────────────


def email_configured() -> bool:
    return bool(settings.EMAIL_HOST)


def deliver_email(notification_id) -> bool:
    from django.core.mail import send_mail

    from notifications.models import Notification, PushDevice

    notification = Notification.objects.select_related("recipient").filter(pk=notification_id).first()
    if notification is None or not email_configured():
        return False
    email = (getattr(notification.recipient, "email", "") or "").strip()
    if not email:
        return False
    device = PushDevice.objects.filter(user_id=notification.recipient_id).order_by("-last_seen_at").first()
    language = device.language if device else catalog.DEFAULT_LANGUAGE
    title, body = catalog.render(notification.type, notification.data, language)
    link = _link(notification)
    send_mail(
        subject=title,
        message=f"{body}\n\n{link}\n",
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[email],
        fail_silently=False,
    )
    return True
