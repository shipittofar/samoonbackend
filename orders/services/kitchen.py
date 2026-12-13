"""The kitchen display queue for one branch.

Orders the kitchen works on: accepted (new, to start), preparing and ready
(waiting to be served or picked up). Pending orders are not shown: someone
must accept them first in the console orders list. Only their count is
given, so the kitchen knows more are coming.

Who: the owner, or staff with kitchen.view or orders.view at that branch.
"""
from __future__ import annotations

from datetime import timedelta

from django.db.models import Prefetch
from django.utils import timezone

from access.authorization.console_workspace import authorize_console_branch
from orders.models import Order, OrderItem, OrderStatus

KITCHEN_VIEW_PERMISSIONS = ("kitchen.view", "orders.view")
KITCHEN_STATUSES = (OrderStatus.CONFIRMED, OrderStatus.PREPARING, OrderStatus.READY)
# Orders older than this are left off the screen (an order never closed
# yesterday should not sit on today's kitchen screen).
KITCHEN_WINDOW = timedelta(hours=24)


def _since(history, status: str):
    """When the order last entered ``status`` (history is oldest first)."""
    found = None
    for h in history:
        if h.status == status:
            found = h.timestamp
    return found


def _customer_name(order: Order) -> str:
    if order.guest_name:
        return order.guest_name
    customer = order.customer
    if customer is None:
        return ""
    first = (getattr(customer, "first_name", "") or "").strip()
    last = (getattr(customer, "last_name", "") or "").strip()
    return f"{first} {last[:1]}.".strip() if last else first


def kitchen_queue(*, user, tenant_id, branch_id) -> dict:
    branch = authorize_console_branch(
        user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=KITCHEN_VIEW_PERMISSIONS
    )
    now = timezone.now()
    since = now - KITCHEN_WINDOW
    orders = (
        Order.objects.filter(branch=branch, status__in=KITCHEN_STATUSES, created_at__gte=since)
        .select_related("customer")
        .prefetch_related(
            Prefetch("items", queryset=OrderItem.objects.prefetch_related("extras__extra").order_by("id")),
            "status_history",
        )
        .order_by("created_at")
    )
    rows = []
    for order in orders:
        history = sorted(order.status_history.all(), key=lambda h: h.timestamp)
        rows.append({
            "id": str(order.id),
            "order_number": order.order_number,
            "status": order.status,
            "order_type": order.order_type,
            "table_number": order.table_number,
            "customer_name": _customer_name(order),
            "notes": order.notes,
            "estimated_time": order.estimated_time,
            "ready_at": order.ready_at,
            "created_at": order.created_at,
            "accepted_at": _since(history, OrderStatus.CONFIRMED) or order.created_at,
            "preparing_at": _since(history, OrderStatus.PREPARING),
            "ready_since": _since(history, OrderStatus.READY),
            "items": [
                {
                    "name": item.name,
                    "quantity": item.quantity,
                    "notes": item.notes,
                    "extras": [link.extra.name for link in item.extras.all() if link.extra_id],
                }
                for item in order.items.all()
            ],
        })
    pending = Order.objects.filter(branch=branch, status=OrderStatus.PENDING, created_at__gte=since).count()
    return {
        "branch_id": str(branch.id),
        "time_zone": getattr(branch, "time_zone", "") or "",
        "server_time": now,
        "pending_count": pending,
        "orders": rows,
    }
