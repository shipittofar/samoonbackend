"""Orders taken by staff in the console (waiter, cashier, owner).

A waiter takes the order at the table or the counter from the branch's own
menu. Differences from an online checkout:

* who: needs ``orders.create`` at that branch (owners always may); the
  customer is optional — an account found by phone, or a walk-in with just a
  name;
* the branch's online-ordering switches (ordering on/off, table ordering,
  which payment methods customers may pick) do not apply: they are about the
  public site. The order is dine-in (table number) or pickup, paid in person
  by cash or card;
* it starts as accepted (the staff took it), so it goes straight to the
  kitchen and is never auto-cancelled for waiting;
* items can be added to it while it is open and unpaid (``orders.edit``);
* ``payments.process`` marks it paid.
"""
from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from access.authorization.console_workspace import get_console_branch, user_has_console_permissions
from notifications import events as notification_events
from orders.models import Order, OrderStatus, OrderType, PaymentMethod, PaymentStatus
from orders.services import payments
from orders.services.orders_bll import OrdersBusinessLogicLayer
from orders.ws.notifications import notify_order_status_change, schedule_console_order_changed

STAFF_ORDER_TYPES = (OrderType.DINE_IN, OrderType.PICKUP)
IN_PERSON_PAYMENTS = (PaymentMethod.CASH, PaymentMethod.CARD)
# Still being made or waiting to be served: more can be added.
OPEN_STATUSES = (OrderStatus.PENDING, OrderStatus.CONFIRMED, OrderStatus.PREPARING, OrderStatus.READY)


def _require(user, branch, *slugs: str, message: str) -> None:
    if not user_has_console_permissions(
        user=user, tenant_id=branch.tenant_id, branch_id=branch.id, permission_slugs=slugs
    ):
        raise PermissionDenied(message)


def _branch_items(bll: OrdersBusinessLogicLayer, branch, items_data):
    """The tenant checks of an online order, plus: every item is on this branch's menu."""
    if not items_data:
        raise ValidationError({"items": "Add at least one item."})
    items = bll._load_and_validate_menu_items(branch.tenant, items_data)
    other = [str(i) for i, item in items.items() if item.branch_id != branch.id]
    if other:
        raise ValidationError({"items": f"Not on this branch's menu: {', '.join(other)}."})
    return items


def find_customer(*, user, tenant_id, branch_id, phone: str):
    """An existing account with this exact phone number, to put the order in
    their history. Shows only a first name and last initial."""
    from accounts import phone as phone_lib
    from accounts.models import User
    from accounts.services.superuser_bll import DEFAULT_COUNTRY_CODE, PhoneNumber

    branch = get_console_branch(tenant_id=tenant_id, branch_id=branch_id)
    _require(user, branch, "orders.create", message="You cannot take orders at this branch.")
    try:
        national = phone_lib.normalize_national(DEFAULT_COUNTRY_CODE, phone or "")
    except phone_lib.InvalidPhoneNumber:
        raise ValidationError({"phone": "Enter a valid phone number."})
    number = PhoneNumber(country_code=DEFAULT_COUNTRY_CODE, national=national)
    found = User.objects.filter(phone_number__in=number.stored_variants(), is_active=True).first()
    if found is None:
        return None
    last = (found.last_name or "").strip()
    return {"id": str(found.id), "name": f"{(found.first_name or '').strip()} {last[:1] + '.' if last else ''}".strip()}


def _staff_table_fields(branch, order_type, data) -> dict:
    if order_type != OrderType.DINE_IN:
        return {"table_number": None, "floor_table": None, "table_code": ""}
    from floorplans.services.tables import table_for_order

    table, code, number = table_for_order(
        branch, table_id=data.get("table_id"), table_number=data.get("table_number")
    )
    return {"table_number": number, "floor_table": table, "table_code": code}


def take_order(*, user, tenant_id, branch_id, data: dict) -> Order:
    bll = OrdersBusinessLogicLayer()
    branch = get_console_branch(tenant_id=tenant_id, branch_id=branch_id)
    if not branch.is_active:
        raise ValidationError({"branch": "This branch is not active."})
    _require(user, branch, "orders.create", message="You cannot take orders at this branch.")

    order_type = data.get("order_type") or OrderType.DINE_IN
    if order_type not in STAFF_ORDER_TYPES:
        raise ValidationError({"order_type": "Staff orders are dine-in or pickup."})
    if order_type == OrderType.DINE_IN and not (data.get("table_number") or data.get("table_id")):
        raise ValidationError({"table_number": "Enter the table number."})
    payment_method = data.get("payment_method") or PaymentMethod.CASH
    if payment_method not in IN_PERSON_PAYMENTS:
        raise ValidationError({"payment_method": "Paid in person: cash or card."})
    paid = bool(data.get("paid"))
    if paid:
        _require(user, branch, "payments.process", message="You cannot take payments.")

    customer = None
    customer_id = data.get("customer_id")
    if customer_id:
        from accounts.models import User

        customer = User.objects.filter(pk=customer_id, is_active=True).first()
        if customer is None:
            raise ValidationError({"customer_id": "Customer not found."})

    items_data = data["items"]
    items = _branch_items(bll, branch, items_data)

    with transaction.atomic():
        order = bll.dal.create_order(
            order_number=bll._generate_order_number(),
            customer=customer,
            branch=branch,
            order_type=order_type,
            payment_method=payment_method,
            payment_status=PaymentStatus.PENDING,
            status=OrderStatus.CONFIRMED,
            **_staff_table_fields(branch, order_type, data),
            notes=data.get("notes", ""),
            taken_by=user,
            guest_name="" if customer else (data.get("guest_name") or "").strip()[:120],
        )
        subtotal = bll._create_items_and_extras(order, items_data, items)
        bll._apply_totals(order, branch.tenant, order_type, subtotal, Decimal("0"))
        order.refresh_from_db()
        from currencies.services import snapshot_order

        snapshot_order(order, None)
        if paid:
            payments.record_rest(order, method=payment_method, actor=user)
        bll.dal.create_status_history(order, OrderStatus.CONFIRMED, note="Taken by staff")
        schedule_console_order_changed(order)
        notification_events.order_created(order)
    return bll.dal.get_order_by_id(order.id)


def console_order(*, user, order_id) -> Order:
    """One order for the console: staff with orders.view at its branch (owners
    and platform superusers too), whoever the customer is."""
    order = OrdersBusinessLogicLayer().dal.get_order_by_id(order_id)
    if order is None:
        raise NotFound("Order not found.")
    _require(user, order.branch, "orders.view", message="You cannot see orders at this branch.")
    return order


def _locked_staff_order(order_id) -> Order:
    order = OrdersBusinessLogicLayer().dal.get_order_by_public_id_for_update(order_id)
    if order is None:
        raise NotFound("Order not found.")
    return order


def add_items(*, user, order_id, items_data) -> Order:
    """More for the same table: adds the items and works the totals out again."""
    bll = OrdersBusinessLogicLayer()
    with transaction.atomic():
        order = _locked_staff_order(order_id)
        _require(user, order.branch, "orders.edit", message="You cannot change orders at this branch.")
        if order.status not in OPEN_STATUSES:
            raise ValidationError({"order": "This order is finished; start a new one."})
        if order.payment_status != PaymentStatus.PENDING or order.payment_method not in IN_PERSON_PAYMENTS:
            raise ValidationError({"order": "Only open orders paid in person can get more items."})
        items = _branch_items(bll, order.branch, items_data)
        was_ready = order.status == OrderStatus.READY
        if was_ready:
            # Everything so far is cooked (orders marked ready before dishes were
            # stamped too); only the new dishes are for the kitchen.
            order.items.filter(kitchen_ready_at__isnull=True).update(kitchen_ready_at=timezone.now())
        bll._create_items_and_extras(order, items_data, items)
        subtotal = sum((i.total_price for i in order.items.all()), Decimal("0"))
        bll._apply_totals(order, order.branch.tenant, order.order_type, subtotal, order.discount_amount or Decimal("0"))
        order.refresh_from_db()
        from currencies.services import snapshot_order

        snapshot_order(order, order.display_currency or None)
        if was_ready:
            bll.dal.update_order_fields(order, status=OrderStatus.PREPARING)
        bll.dal.create_status_history(order, order.status, note="Items added by staff")
        schedule_console_order_changed(order)
        if was_ready:
            transaction.on_commit(lambda: notify_order_status_change(order))
    return bll.dal.get_order_by_id(order.id)


def mark_paid(*, user, order_id, payment_method: str | None = None) -> Order:
    """The customer paid at the counter or the table (cash or card)."""
    bll = OrdersBusinessLogicLayer()
    with transaction.atomic():
        order = _locked_staff_order(order_id)
        _require(user, order.branch, "payments.process", message="You cannot take payments.")
        if order.status == OrderStatus.CANCELLED:
            raise ValidationError({"order": "This order was cancelled."})
        if order.payment_status == PaymentStatus.PAID:
            return bll.dal.get_order_by_id(order.id)
        method = payment_method or order.payment_method
        if method not in IN_PERSON_PAYMENTS or order.payment_method not in IN_PERSON_PAYMENTS:
            raise ValidationError({"payment_method": "Only cash or card orders are paid in person."})
        payments.record_rest(order, method=method, actor=user)
        schedule_console_order_changed(order)
        transaction.on_commit(lambda: notify_order_status_change(order))
    return bll.dal.get_order_by_id(order.id)
