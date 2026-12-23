"""Doing a request once, however many times it arrives.

The client sends an ``idempotency_key`` it made for this submission. The key is
stored in the same database transaction as the work: a repeat that arrives
while the first is still running waits for it (unique key), then gets the same
order back. If the first one failed, its key was rolled back with it and the
repeat is carried out normally. Without a key (older clients) nothing changes.
"""
from __future__ import annotations

import hashlib
import json

from django.db import IntegrityError, transaction

from core.exceptions import IdempotencyKeyReusedException
from orders.models import Order, OrderRequestKey

# Not part of what was asked for: a repeat may differ in these.
IGNORED = ("idempotency_key", "ready_at")


def _fingerprint(payload: dict) -> str:
    content = {k: v for k, v in payload.items() if k not in IGNORED}
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def once(*, action: str, actor, key: str | None, payload: dict, run) -> Order:
    """Return ``run()`` (an order), or the order an earlier same request made."""
    if not key:
        return run()
    full_key = f"{action}:{actor.pk}:{key}"
    fingerprint = _fingerprint(payload)
    with transaction.atomic():
        try:
            with transaction.atomic():
                row = OrderRequestKey.objects.create(key=full_key, fingerprint=fingerprint)
        except IntegrityError:
            row = OrderRequestKey.objects.get(key=full_key)
            if row.fingerprint != fingerprint:
                raise IdempotencyKeyReusedException()
            from orders.selectors import OrdersDataAccessLayer

            return OrdersDataAccessLayer().get_order_by_id(row.order_id)
        order = run()
        row.order_id = order.id
        row.save(update_fields=["order"])
        return order
