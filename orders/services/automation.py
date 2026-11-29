"""Orders nobody accepted (run by Celery beat, see orders/tasks.py).

Per branch (console branch settings, 0 turns either off):
  * order_warn_minutes (default 10): the staff are warned once.
  * order_auto_cancel_minutes (default 30): the order is cancelled, wallet
    payments refunded, and the customer and staff told.
A warning is skipped when cancelling comes first anyway.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from notifications import events as notification_events
from orders.models import Order, OrderStatus

logger = logging.getLogger(__name__)

BATCH = 500


def handle_unaccepted(now=None) -> dict:
    now = now or timezone.now()
    from orders.services.orders_bll import OrdersBusinessLogicLayer

    bll = OrdersBusinessLogicLayer()
    warned = cancelled = 0
    pending = (
        Order.objects.filter(status=OrderStatus.PENDING, created_at__lte=now - timedelta(minutes=1))
        .select_related("branch", "branch__tenant", "customer")
        .order_by("created_at")[:BATCH]
    )
    for order in pending:
        branch = order.branch
        waited = now - order.created_at
        cancel_after = branch.order_auto_cancel_minutes or 0
        warn_after = branch.order_warn_minutes or 0

        if cancel_after and waited >= timedelta(minutes=cancel_after):
            try:
                if bll.auto_cancel_unaccepted(order_id=order.id, minutes=cancel_after):
                    cancelled += 1
                    logger.info("order %s cancelled automatically after %s min", order.order_number, cancel_after)
            except Exception:  # noqa: BLE001 — one bad order must not stop the rest
                logger.exception("could not auto-cancel order %s", order.id)
            continue

        if (
            warn_after
            and order.pending_warned_at is None
            and waited >= timedelta(minutes=warn_after)
            and not (cancel_after and warn_after >= cancel_after)
        ):
            with transaction.atomic():
                claimed = Order.objects.filter(
                    pk=order.pk, status=OrderStatus.PENDING, pending_warned_at__isnull=True
                ).update(pending_warned_at=now)
                if claimed:
                    notification_events.order_pending_warning(order, minutes=int(waited.total_seconds() // 60))
                    warned += 1
    return {"warned": warned, "cancelled": cancelled}
