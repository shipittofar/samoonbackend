"""The kitchen display queue for one branch.

Orders the kitchen works on: accepted (new, to start), preparing and ready
(waiting to be served or picked up). Pending orders are not shown: someone
must accept them first in the console orders list. Only their count is
given, so the kitchen knows more are coming.

Timing (branch.kitchen_timing_enabled): each dish of an order gets a start
time so the whole order is ready together, hot. The order's target time is
when its slowest open dish can be done (from now, or from when it was
started); a pickup wanted later moves the target to that time. Each dish
starts at target - its preparation minutes.

Batches (branch.kitchen_batch_alerts_enabled): the same dish in several open
lines whose start times fall within the branch's window (minutes), with at
least one not started yet, is one batch: the cook makes it in one go, adding
ingredients to the pan already on the fire.

Who: the owner, or staff with kitchen.view or orders.view at that branch
(reading); kitchen.manage or orders.manage (dish steps, as for order
steps); kitchen.manage (settings).
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from access.authorization.console_workspace import authorize_console_branch
from orders.models import Order, OrderItem, OrderStatus

KITCHEN_VIEW_PERMISSIONS = ("kitchen.view", "orders.view")
KITCHEN_MANAGE_PERMISSIONS = ("kitchen.manage", "orders.manage")
KITCHEN_STATUSES = (OrderStatus.CONFIRMED, OrderStatus.PREPARING, OrderStatus.READY)
# Orders the kitchen still cooks for (timing and batches).
COOKING_STATUSES = (OrderStatus.CONFIRMED, OrderStatus.PREPARING)
# Orders older than this are left off the screen (an order never closed
# yesterday should not sit on today's kitchen screen).
KITCHEN_WINDOW = timedelta(hours=24)

ITEM_STEPS = ("start", "ready", "reset")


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


def kitchen_settings(branch) -> dict:
    return {
        "timing_enabled": branch.kitchen_timing_enabled,
        "batch_alerts_enabled": branch.kitchen_batch_alerts_enabled,
        "batch_window_minutes": branch.kitchen_batch_window_minutes,
        "default_prep_minutes": branch.kitchen_default_prep_minutes,
    }


def _prep(item: OrderItem, default: int) -> tuple[int, bool]:
    """Minutes the line takes, and whether that is known (not the default)."""
    minutes = item.prep_minutes
    if minutes is None and item.menu_item_id:
        minutes = getattr(item.menu_item, "preparation_time", None)
    if minutes is None:
        return default, False
    return int(minutes), True


def _plan_order(order: Order, items: list[OrderItem], *, now, default_prep: int):
    """The order's target time and each open line's start time."""
    open_items = [i for i in items if i.kitchen_ready_at is None]
    if not open_items:
        return None, {}
    finishes = []
    for item in open_items:
        minutes, _ = _prep(item, default_prep)
        finishes.append((item.kitchen_started_at or now) + timedelta(minutes=minutes))
    target = max(finishes)
    if order.ready_at and order.ready_at > target:
        target = order.ready_at
    start_by = {}
    for item in open_items:
        if item.kitchen_started_at is None:
            minutes, _ = _prep(item, default_prep)
            start_by[item.id] = target - timedelta(minutes=minutes)
    return target, start_by


def _batches(lines, *, now, window_minutes: int) -> tuple[list[dict], dict]:
    """Same dish, start times within the window, one still to start.

    ``lines`` holds (order, item, start_by or None). Returns the batches and
    the batch key of each line in one.
    """
    window = timedelta(minutes=window_minutes)
    by_dish = defaultdict(list)
    for order, item, start_by in lines:
        if item.kitchen_ready_at is not None or not item.menu_item_id:
            continue
        # When the line is (or should be) on the fire.
        when = item.kitchen_started_at or max(start_by or now, now)
        by_dish[item.menu_item_id].append((when, order, item))

    batches, key_of = [], {}
    for menu_item_id, entries in by_dish.items():
        entries.sort(key=lambda e: (e[0], e[2].id))
        i = 0
        while i < len(entries):
            anchor = entries[i][0]
            group = [entries[i]]
            j = i + 1
            while j < len(entries) and entries[j][0] - anchor <= window:
                group.append(entries[j])
                j += 1
            i = j
            if len(group) < 2 or all(e[2].kitchen_started_at for e in group):
                continue
            key = f"{menu_item_id}:{group[0][2].id}"
            batches.append({
                "key": key,
                "menu_item_id": str(menu_item_id),
                "name": group[0][2].name,
                "start_at": anchor,
                "total_quantity": sum(e[2].quantity for e in group),
                "started_quantity": sum(e[2].quantity for e in group if e[2].kitchen_started_at),
                "lines": [
                    {
                        "item_id": str(item.id),
                        "order_id": str(order.id),
                        "order_number": order.order_number,
                        "table_number": order.table_number,
                        "quantity": item.quantity,
                        "notes": item.notes,
                        "started": item.kitchen_started_at is not None,
                        "added_at": item.added_at,
                    }
                    for _, order, item in group
                ],
            })
            for _, _, item in group:
                key_of[item.id] = key
    batches.sort(key=lambda b: b["start_at"])
    return batches, key_of


def _queue_for(branch) -> dict:
    now = timezone.now()
    since = now - KITCHEN_WINDOW
    settings = kitchen_settings(branch)
    default_prep = settings["default_prep_minutes"]
    orders = list(
        Order.objects.filter(branch=branch, status__in=KITCHEN_STATUSES, created_at__gte=since)
        .select_related("customer")
        .prefetch_related(
            Prefetch(
                "items",
                queryset=OrderItem.objects.select_related("menu_item").prefetch_related("extras__extra").order_by("id"),
            ),
            "status_history",
        )
        .order_by("created_at")
    )

    plans, lines = {}, []
    for order in orders:
        items = list(order.items.all())
        if settings["timing_enabled"] and order.status in COOKING_STATUSES:
            target, start_by = _plan_order(order, items, now=now, default_prep=default_prep)
        else:
            target, start_by = None, {}
        plans[order.id] = (target, start_by)
        if order.status in COOKING_STATUSES:
            lines.extend((order, item, start_by.get(item.id)) for item in items)

    if settings["batch_alerts_enabled"]:
        batches, key_of = _batches(lines, now=now, window_minutes=settings["batch_window_minutes"])
    else:
        batches, key_of = [], {}

    rows = []
    for order in orders:
        history = sorted(order.status_history.all(), key=lambda h: h.timestamp)
        target, start_by = plans[order.id]
        items = []
        for item in order.items.all():
            minutes, known = _prep(item, default_prep)
            items.append({
                "id": str(item.id),
                "menu_item_id": str(item.menu_item_id) if item.menu_item_id else None,
                "name": item.name,
                "quantity": item.quantity,
                "notes": item.notes,
                "extras": [link.extra.name for link in item.extras.all() if link.extra_id],
                "prep_minutes": minutes,
                "prep_known": known,
                "added_at": item.added_at,
                "start_by": start_by.get(item.id),
                "started_at": item.kitchen_started_at,
                "done_at": item.kitchen_ready_at,
                "batch": key_of.get(item.id),
            })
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
            "target_at": target,
            "created_at": order.created_at,
            "accepted_at": _since(history, OrderStatus.CONFIRMED) or order.created_at,
            "preparing_at": _since(history, OrderStatus.PREPARING),
            "ready_since": _since(history, OrderStatus.READY),
            "items": items,
        })
    pending = Order.objects.filter(branch=branch, status=OrderStatus.PENDING, created_at__gte=since).count()
    return {
        "branch_id": str(branch.id),
        "time_zone": getattr(branch, "time_zone", "") or "",
        "server_time": now,
        "pending_count": pending,
        "settings": settings,
        "batches": batches,
        "orders": rows,
    }


def kitchen_queue(*, user, tenant_id, branch_id) -> dict:
    branch = authorize_console_branch(
        user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=KITCHEN_VIEW_PERMISSIONS
    )
    return _queue_for(branch)


def kitchen_item_step(*, user, tenant_id, branch_id, item_ids, step: str) -> dict:
    """Start, finish or reset dishes (one line or a whole batch).

    Starting the first dish of an accepted order moves it to preparing;
    finishing its last open dish moves it to ready.
    """
    from orders.services.orders_bll import OrdersBusinessLogicLayer
    from orders.ws.notifications import schedule_console_order_changed

    if step not in ITEM_STEPS:
        raise ValidationError({"step": f"One of: {', '.join(ITEM_STEPS)}."})
    branch = authorize_console_branch(
        user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=KITCHEN_MANAGE_PERMISSIONS
    )
    wanted = {int(i) for i in item_ids}
    if not wanted:
        raise ValidationError({"item_ids": "Choose at least one dish."})
    bll = OrdersBusinessLogicLayer()
    with transaction.atomic():
        items = list(
            OrderItem.objects.select_for_update()
            .filter(id__in=wanted, order__branch=branch, order__status__in=COOKING_STATUSES)
        )
        if len(items) != len(wanted):
            raise ValidationError({"item_ids": "Some dishes are not open in this kitchen."})
        now = timezone.now()
        for item in items:
            if step == "start":
                item.kitchen_started_at = item.kitchen_started_at or now
            elif step == "ready":
                item.kitchen_started_at = item.kitchen_started_at or now
                item.kitchen_ready_at = item.kitchen_ready_at or now
            else:
                item.kitchen_started_at = None
                item.kitchen_ready_at = None
            item.save(update_fields=["kitchen_started_at", "kitchen_ready_at"])

        for order_id in sorted({item.order_id for item in items}, key=str):
            order = Order.objects.get(pk=order_id)
            lines = list(order.items.all())
            if step != "reset" and order.status == OrderStatus.CONFIRMED:
                order = bll.update_order_status(user=user, public_id=order.id, new_status=OrderStatus.PREPARING)
            if (
                step == "ready"
                and order.status == OrderStatus.PREPARING
                and all(line.kitchen_ready_at for line in lines)
            ):
                order = bll.update_order_status(user=user, public_id=order.id, new_status=OrderStatus.READY)
            else:
                schedule_console_order_changed(order)
    return _queue_for(branch)


SETTING_FIELDS = {
    "timing_enabled": "kitchen_timing_enabled",
    "batch_alerts_enabled": "kitchen_batch_alerts_enabled",
    "batch_window_minutes": "kitchen_batch_window_minutes",
    "default_prep_minutes": "kitchen_default_prep_minutes",
}


def get_kitchen_settings(*, user, tenant_id, branch_id) -> dict:
    branch = authorize_console_branch(
        user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=KITCHEN_VIEW_PERMISSIONS
    )
    return kitchen_settings(branch)


def update_kitchen_settings(*, user, tenant_id, branch_id, data: dict) -> dict:
    # Settings: kitchen.manage only (the head cook, the manager, the owner),
    # not every role that may move orders.
    branch = authorize_console_branch(
        user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=("kitchen.manage",)
    )
    changed = []
    for key, field in SETTING_FIELDS.items():
        if key in data:
            setattr(branch, field, data[key])
            changed.append(field)
    if changed:
        branch.save(update_fields=[*changed, "updated_at"])
    return kitchen_settings(branch)
