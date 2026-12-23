"""Events that are neither lost nor handled twice.

``emit`` stores the event with the change that caused it. ``deliver`` later runs
each consumer in one transaction with the note that it is done: if the server
stops halfway, both are undone and the next run starts again. This holds for
work in this database; a consumer that calls another system must be repeatable.

No consumer exists yet and nothing runs ``deliver`` on a schedule. The first
one comes with stock taken by sales (section 1.9 of the design).
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from bizcore.models import DeliveryStatus, DomainEvent, EventDelivery

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 10
_consumers: dict[str, dict[str, callable]] = {}


def consumer(event_type: str, name: str, handler) -> None:
    _consumers.setdefault(event_type, {})[name] = handler


def emit(*, tenant_id, type: str, key: str, payload: dict) -> DomainEvent:
    if not connection.in_atomic_block:
        raise RuntimeError("An event is stored in the transaction of the change it is about.")
    event = DomainEvent.objects.create(tenant_id=tenant_id, type=type, key=f"{type}:{key}", payload=payload)
    EventDelivery.objects.bulk_create(
        [EventDelivery(event=event, consumer=name, next_try_at=timezone.now()) for name in _consumers.get(type, {})])
    return event


def deliver(limit: int = 100) -> dict:
    """Handle what is due. Several workers may run it at once."""
    done = failed = 0
    seen: list[int] = []
    for _ in range(limit):
        with transaction.atomic():
            row = (EventDelivery.objects.select_for_update(skip_locked=True, of=("self",)).select_related("event")
                   .filter(status=DeliveryStatus.PENDING, next_try_at__lte=timezone.now())
                   .exclude(pk__in=seen).order_by("event_id").first())
            if row is None:
                break
            seen.append(row.pk)
            row.attempts += 1
            try:
                handler = _consumers.get(row.event.type, {}).get(row.consumer)
                if handler is None:
                    raise LookupError(f"No consumer called {row.consumer}.")
                with transaction.atomic():
                    handler(row.event)
                    # Rules checked only at commit must fail here, as this event's
                    # own failure, not later as an error that stops the queue.
                    connection.check_constraints()
            except Exception as exc:  # noqa: BLE001 — kept with the event, tried again
                logger.exception("Event %s failed for %s", row.event_id, row.consumer)
                row.last_error = f"{type(exc).__name__}: {exc}"[:2000]
                row.next_try_at = timezone.now() + timedelta(seconds=min(3600, 15 * 2 ** row.attempts))
                if row.attempts >= MAX_ATTEMPTS:
                    row.status = DeliveryStatus.FAILED
                failed += 1
            else:
                row.status, row.done_at, row.last_error = DeliveryStatus.DONE, timezone.now(), ""
                done += 1
            row.save()
    return {"done": done, "failed": failed}


def retry(delivery_id) -> None:
    """After a person fixed the cause."""
    EventDelivery.objects.filter(pk=delivery_id, status=DeliveryStatus.FAILED).update(
        status=DeliveryStatus.PENDING, attempts=0, next_try_at=timezone.now())
