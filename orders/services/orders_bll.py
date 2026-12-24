# orders/services/orders_bll.py
import uuid
from collections import Counter
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from addresses.services.address_domain_service import AddressDomainService
from orders.selectors import OrdersDataAccessLayer
from orders.models import Order, OrderItemExtra, OrderStatus, OrderType, PaymentMethod, PaymentStatus
from core.exceptions import (
    AddressNotFoundException,
    BranchNotFoundException,
    CashOnDeliveryNotEnabledException,
    DeliveryAddressRequiredException,
    ExtraNotAvailableException,
    ExtraSelectionException,
    InvalidDiscountCodeException,
    InvalidOrderStatusTransitionException,
    MenuItemNotFoundException,
    MenuItemNotInTenantException,
    MenuItemUnavailableException,
    MinimumOrderNotMetException,
    NotTenantOwnerException,
    OrderingDisabledException,
    OrderNotCancellableException,
    OrderNotEditableException,
    OrderNotFoundException,
    OrderTypeNotEnabledException,
    PaymentMethodNotEnabledException,
    TableNumberRequiredException,
    TenantNotFoundException,
    UserNotFoundException,
)
from menu.utils.item_compat import compute_discounted_price
from notifications import events as notification_events
from orders.services import payments
from orders.ws.notifications import (
    notify_order_status_change,
    schedule_console_order_changed,
)


# Paid through a payment provider. None is connected yet, so an order placed by
# a customer with these would never be paid: refused until there is one. (Staff
# taking a card payment in person go through staff_orders, not here.)
METHODS_WITHOUT_GATEWAY = frozenset({PaymentMethod.CARD, PaymentMethod.ONLINE})

CANCELLABLE_STATUSES = {OrderStatus.PENDING, OrderStatus.CONFIRMED}

# Steps the kitchen display takes (kitchen.manage is enough for these).
KITCHEN_STATUS_STEPS = frozenset({OrderStatus.PREPARING, OrderStatus.READY})

STATUS_TRANSITIONS = {
    OrderStatus.PENDING: {OrderStatus.CONFIRMED, OrderStatus.CANCELLED},
    OrderStatus.CONFIRMED: {OrderStatus.PREPARING, OrderStatus.CANCELLED},
    OrderStatus.PREPARING: {OrderStatus.READY, OrderStatus.CANCELLED},
    OrderStatus.READY: {
        OrderStatus.SERVED,
        OrderStatus.DELIVERED,
        OrderStatus.PICKED_UP,
        OrderStatus.COMPLETED,
        # Cooked but never collected (staff only: see CANCELLABLE_STATUSES).
        OrderStatus.CANCELLED,
    },
    OrderStatus.DELIVERED: {OrderStatus.COMPLETED},
    OrderStatus.SERVED: set(),
    OrderStatus.COMPLETED: set(),
    OrderStatus.CANCELLED: set(),
}


class OrdersBusinessLogicLayer:
    """
    Order creation/editing rules: validation, price snapshotting,
    tax/service-charge/discount calculation. Talks to the database only
    through the DAL.
    """

    def __init__(
        self,
        dal: Optional[OrdersDataAccessLayer] = None,
        address_bll: Optional[AddressDomainService] = None,
    ):
        self.dal = dal or OrdersDataAccessLayer()
        self.address_domain = address_bll or AddressDomainService()

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    def create_order(self, *, customer, validated_data: dict) -> Order:
        branch = self._get_active_branch(validated_data["branch_id"])
        tenant = branch.tenant
        order_type = validated_data["order_type"]

        self._validate_order_type_requirements(order_type, validated_data)
        self._validate_branch_checkout(
            branch,
            order_type=order_type,
            payment_method=validated_data["payment_method"],
        )

        items_data = validated_data["items"]
        menu_items_by_id = self._load_and_validate_menu_items(
            tenant, items_data)
        self._validate_items_on_branch(branch, menu_items_by_id)

        discount_amount = self._resolve_discount(
            tenant, validated_data.get("discount_code", "")
        )

        with transaction.atomic():
            delivery_address = None
            if order_type == OrderType.DELIVERY:
                delivery_address = self._resolve_delivery_address_snapshot(
                    customer, validated_data["delivery_address"], branch
                )

            order = self.dal.create_order(
                order_number=self._generate_order_number(),
                customer=customer,
                branch=branch,
                order_type=order_type,
                payment_method=validated_data["payment_method"],
                status=OrderStatus.PENDING,
                **self._table_fields(branch, order_type, validated_data),
                delivery_address=delivery_address,
                discount_code=validated_data.get("discount_code", ""),
                notes=validated_data.get("notes", ""),
                ready_at=validated_data.get("ready_at"),
            )

            subtotal = self._create_items_and_extras(
                order, items_data, menu_items_by_id)
            self._validate_minimum_order(branch, subtotal)
            self._apply_totals(order, tenant, order_type,
                               subtotal, discount_amount)
            order.refresh_from_db()
            from currencies.services import snapshot_order

            snapshot_order(order, validated_data.get("display_currency"))
            if order.payment_method == PaymentMethod.WALLET:
                # Same database transaction: not enough balance = no order.
                from wallet.services import pay_order

                pay_order(order, customer=customer)
                payments.record_wallet_payment(order)

            self.dal.create_status_history(order, OrderStatus.PENDING)
            schedule_console_order_changed(order)
            notification_events.order_created(order)

        return self.dal.get_order_by_id(order.id)

    # ------------------------------------------------------------------
    # List / retrieve
    # ------------------------------------------------------------------
    def list_orders_for_customer(self, customer):
        return self.dal.get_orders_for_customer(customer.id)

    def get_order_detail(self, customer, public_id: UUID) -> Order:
        order = self.dal.get_order_by_public_id_for_customer(
            public_id, customer.id)
        if order is None:
            raise OrderNotFoundException()
        return order

    # ------------------------------------------------------------------
    # Update (reorder)
    # ------------------------------------------------------------------
    def update_order(self, *, customer, public_id: UUID, validated_data: dict) -> Order:
        branch = self._get_active_branch(validated_data["branch_id"])
        tenant = branch.tenant
        order_type = validated_data["order_type"]

        self._validate_order_type_requirements(order_type, validated_data)
        self._validate_branch_checkout(
            branch,
            order_type=order_type,
            payment_method=validated_data["payment_method"],
        )

        items_data = validated_data["items"]
        menu_items_by_id = self._load_and_validate_menu_items(
            tenant, items_data)
        self._validate_items_on_branch(branch, menu_items_by_id)

        discount_amount = self._resolve_discount(
            tenant, validated_data.get("discount_code", "")
        )

        with transaction.atomic():
            order = self.dal.get_order_by_public_id_for_update(public_id)
            if order is None or order.customer_id != customer.id:
                raise OrderNotFoundException()

            if order.status != OrderStatus.PENDING:
                raise OrderNotEditableException()
            # Money already taken from the wallet is not adjusted by an edit,
            # and an edit takes no payment: cancel (refunded) and order again.
            if (
                order.payment_status != PaymentStatus.PENDING
                or order.paid_amount > 0
                or PaymentMethod.WALLET in (order.payment_method, validated_data["payment_method"])
            ):
                raise OrderNotEditableException(
                    "Orders paid from the wallet cannot be edited; cancel the order and place a new one."
                )
            if order.branch_id != branch.id:
                raise OrderNotEditableException("An order cannot be moved to another branch.")

            self.dal.delete_order_items(order)

            delivery_address = None
            if order_type == OrderType.DELIVERY:
                delivery_address = self._resolve_delivery_address_snapshot(
                    customer, validated_data["delivery_address"], branch
                )

            self.dal.update_order_fields(
                order,
                branch=branch,
                order_type=order_type,
                payment_method=validated_data["payment_method"],
                **self._table_fields(branch, order_type, validated_data),
                delivery_address=delivery_address,
                discount_code=validated_data.get("discount_code", ""),
                notes=validated_data.get("notes", ""),
            )

            subtotal = self._create_items_and_extras(
                order, items_data, menu_items_by_id)
            self._validate_minimum_order(branch, subtotal)
            self._apply_totals(order, tenant, order_type,
                               subtotal, discount_amount)
            order.refresh_from_db()
            from currencies.services import snapshot_order

            snapshot_order(order, validated_data.get("display_currency") or order.display_currency or None)
            schedule_console_order_changed(order)

        return self.dal.get_order_by_id(order.id)

    # ------------------------------------------------------------------
    # Cancel
    # ------------------------------------------------------------------
    def cancel_order(self, *, customer, public_id: UUID) -> Order:
        with transaction.atomic():
            order = self.dal.get_order_by_public_id_for_update(public_id)
            if order is None or order.customer_id != customer.id:
                raise OrderNotFoundException()

            if order.status == OrderStatus.CANCELLED:
                return order

            if order.status not in CANCELLABLE_STATUSES:
                raise OrderNotCancellableException()

            self.dal.update_order_fields(order, status=OrderStatus.CANCELLED)
            self.dal.create_status_history(
                order, OrderStatus.CANCELLED, note="Cancelled by customer"
            )
            payments.refund_cancelled(order, actor=customer)
            schedule_console_order_changed(order)
            transaction.on_commit(lambda: notify_order_status_change(order))
            notification_events.order_status_changed(order, actor=customer)

        return self.dal.get_order_by_id(order.id)

    def admin_cancel_order(self, *, order: Order, actor=None) -> Order:
        """Cancel an order from Django Admin without requiring the customer actor.
        Money goes back only when ``actor`` may give refunds."""
        with transaction.atomic():
            locked = self.dal.get_order_by_public_id_for_update(order.id)
            if locked is None:
                raise OrderNotFoundException()
            if locked.status == OrderStatus.CANCELLED:
                return locked
            allowed_next = STATUS_TRANSITIONS.get(locked.status, set())
            if OrderStatus.CANCELLED not in allowed_next:
                raise OrderNotCancellableException()
            self.dal.update_order_fields(locked, status=OrderStatus.CANCELLED)
            self.dal.create_status_history(
                locked, OrderStatus.CANCELLED, note="Cancelled in Django Admin"
            )
            payments.refund_cancelled(
                locked, actor=actor, methods=payments.methods_to_refund(actor, locked.branch)
            )
            schedule_console_order_changed(locked)
            transaction.on_commit(lambda: notify_order_status_change(locked))
            notification_events.order_status_changed(locked)
        return self.dal.get_order_by_id(locked.id)

    def auto_cancel_unaccepted(self, *, order_id, minutes: int) -> bool:
        """Cancel an order nobody accepted within ``minutes`` (scheduled job).
        Refunds wallet payments; tells the customer and the staff. False when
        the order is no longer pending."""
        with transaction.atomic():
            order = self.dal.get_order_by_public_id_for_update(order_id)
            if order is None or order.status != OrderStatus.PENDING:
                return False
            self.dal.update_order_fields(order, status=OrderStatus.CANCELLED)
            self.dal.create_status_history(
                order, OrderStatus.CANCELLED, note=f"Cancelled automatically: not accepted within {minutes} minutes"
            )
            payments.refund_cancelled(order)
            schedule_console_order_changed(order)
            transaction.on_commit(lambda: notify_order_status_change(order))
            notification_events.order_auto_cancelled(order, minutes=minutes)
        return True

    # ------------------------------------------------------------------
    # Status update: owner, platform superuser, or staff of that branch
    # with orders.manage (orders.cancel to cancel)
    # ------------------------------------------------------------------
    def update_order_status(self, *, user, public_id: UUID, new_status: str) -> Order:
        from access.authorization.console_workspace import user_has_console_permissions

        with transaction.atomic():
            order = self.dal.get_order_by_public_id_for_update(public_id)
            if order is None:
                raise OrderNotFoundException()

            if new_status == OrderStatus.CANCELLED:
                needed = ("orders.cancel",)
            elif new_status in KITCHEN_STATUS_STEPS:
                # The kitchen starts an order and marks it ready.
                needed = ("orders.manage", "kitchen.manage")
            else:
                needed = ("orders.manage",)
            if not user_has_console_permissions(
                user=user,
                tenant_id=order.branch.tenant_id,
                branch_id=order.branch_id,
                permission_slugs=needed,
            ):
                raise NotTenantOwnerException()  # same 403 code as before

            allowed_next_statuses = STATUS_TRANSITIONS.get(order.status, set())
            if new_status not in allowed_next_statuses:
                raise InvalidOrderStatusTransitionException(
                    f"Cannot move order from '{order.status}' to '{new_status}'."
                )

            if (
                    new_status == OrderStatus.DELIVERED
                    and order.order_type != OrderType.DELIVERY
            ):
                raise InvalidOrderStatusTransitionException(
                    "Only delivery orders can be marked as out for delivery."
                )

            if (
                    new_status == OrderStatus.PICKED_UP
                    and order.order_type != OrderType.PICKUP
            ):
                raise InvalidOrderStatusTransitionException(
                    "Only pickup orders can be marked as picked up."
                )

            if (
                    new_status == OrderStatus.SERVED
                    and order.order_type != OrderType.DINE_IN
            ):
                raise InvalidOrderStatusTransitionException(
                    "Only dine-in orders can be marked as served."
                )

            if (
                    new_status == OrderStatus.COMPLETED
                    and order.order_type == OrderType.DINE_IN
            ):
                raise InvalidOrderStatusTransitionException(
                    "Dine-in orders are final once served."
                )

            self.dal.update_order_fields(order, status=new_status)
            self.dal.create_status_history(order, new_status)
            if new_status == OrderStatus.READY:
                # Marked ready as a whole: dishes added later are the only open ones.
                order.items.filter(kitchen_ready_at__isnull=True).update(kitchen_ready_at=timezone.now())
            if new_status == OrderStatus.CANCELLED:
                payments.refund_cancelled(
                    order, actor=user, methods=payments.methods_to_refund(user, order.branch)
                )
            else:
                # Done (served / delivered / picked up / completed): commission
                # and hold period for the business (once per order).
                from loyalty.services import on_order_done as loyalty_order_done
                from referrals.services import on_order_done as referral_order_done
                from settlement.services import on_order_done

                on_order_done(order)
                loyalty_order_done(order)
                referral_order_done(order)
            schedule_console_order_changed(order)
            transaction.on_commit(lambda: notify_order_status_change(order))
            notification_events.order_status_changed(order, actor=user)

        return self.dal.get_order_by_id(order.id)

    def list_orders_for_console(
        self,
        *,
        user,
        tenant_id: UUID,
        branch_id: UUID,
    ):
        from access.authorization.console_workspace import (
            ORDERS_CONSOLE_PERMISSIONS,
            authorize_console_branch,
        )

        # Owner, platform superuser, or staff with orders.view at this branch
        # (the same rule as the pending-order count).
        authorize_console_branch(
            user=user,
            tenant_id=tenant_id,
            branch_id=branch_id,
            permission_slugs=ORDERS_CONSOLE_PERMISSIONS,
        )
        return self.dal.list_orders_for_console(
            tenant_id=tenant_id,
            branch_id=branch_id,
        )

    def get_pending_order_count(
        self,
        *,
        user,
        tenant_id: UUID,
        branch_id: UUID,
    ) -> int:
        from access.authorization.console_workspace import (
            ORDERS_CONSOLE_PERMISSIONS,
            authorize_console_branch,
        )

        authorize_console_branch(
            user=user,
            tenant_id=tenant_id,
            branch_id=branch_id,
            permission_slugs=ORDERS_CONSOLE_PERMISSIONS,
        )
        return self.dal.count_pending_orders_for_branch(
            tenant_id=tenant_id,
            branch_id=branch_id,
        )

    def list_orders_for_console_tenant(
        self,
        *,
        user,
        tenant_id: UUID,
        branch_id: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
        customer_id: Optional[str] = None,
        refund_due: bool = False,
    ):
        from access.authorization.console_workspace import (
            ORDERS_CONSOLE_PERMISSIONS,
            authorize_console_branch,
            user_has_console_permissions,
            user_is_tenant_owner,
        )
        from tenants.models import Branch

        tenant = self.dal.get_tenant_for_console(tenant_id=tenant_id)
        if tenant is None:
            raise TenantNotFoundException()

        branch_ids = None
        if branch_id:
            try:
                branch_id = UUID(str(branch_id))
            except ValueError:
                raise BranchNotFoundException()
            authorize_console_branch(
                user=user,
                tenant_id=tenant_id,
                branch_id=branch_id,
                permission_slugs=ORDERS_CONSOLE_PERMISSIONS,
            )
        elif not user_is_tenant_owner(user=user, tenant_id=tenant_id):
            # Staff see the branches where they hold orders.view, nothing else.
            branch_ids = [
                b_id
                for b_id in Branch.objects.filter(tenant_id=tenant_id).values_list("id", flat=True)
                if user_has_console_permissions(
                    user=user,
                    tenant_id=tenant_id,
                    branch_id=b_id,
                    permission_slugs=ORDERS_CONSOLE_PERMISSIONS,
                )
            ]
            if not branch_ids:
                raise NotTenantOwnerException()  # same 403 code as before

        if customer_id:
            try:
                customer_id = UUID(str(customer_id))
            except ValueError:
                raise UserNotFoundException()

        return self.dal.list_orders_for_console_tenant(
            tenant_id=tenant_id,
            branch_id=branch_id or None,
            status=status,
            search=search,
            branch_ids=branch_ids,
            customer_id=customer_id or None,
            refund_due=refund_due,
        )

    def list_customers_for_console_tenant(
        self,
        *,
        user,
        tenant_id: UUID,
        branch_id: Optional[str] = None,
        search: Optional[str] = None,
    ):
        from accounts.selectors.console_customers_dal import (
            ConsoleCustomersDataAccessLayer,
        )

        tenant = self.dal.get_tenant_for_console(tenant_id=tenant_id)
        if tenant is None:
            raise TenantNotFoundException()

        self._assert_console_tenant_owner(user=user, tenant=tenant)

        resolved_branch_id = None
        if branch_id:
            try:
                branch = self.dal.get_branch_for_console(
                    tenant_id=tenant_id,
                    branch_id=branch_id,
                )
            except (TypeError, ValueError):
                raise BranchNotFoundException()
            if branch is None:
                raise BranchNotFoundException()
            resolved_branch_id = branch.id

        return ConsoleCustomersDataAccessLayer.list_customers_for_console_tenant(
            tenant_id=tenant_id,
            branch_id=resolved_branch_id,
            search=search,
        )

    def get_customer_for_console_tenant(self, *, user, tenant_id: UUID, customer_id: UUID):
        """One customer with their activity at this business. Same access rule
        as the customer list; people who never ordered or booked here are 404."""
        from accounts.selectors.console_customers_dal import (
            ConsoleCustomersDataAccessLayer,
        )

        tenant = self.dal.get_tenant_for_console(tenant_id=tenant_id)
        if tenant is None:
            raise TenantNotFoundException()
        self._assert_console_tenant_owner(user=user, tenant=tenant)

        customer = ConsoleCustomersDataAccessLayer.get_customer_for_console_tenant(
            tenant_id=tenant_id, customer_id=customer_id
        )
        if customer is None:
            raise UserNotFoundException()
        return customer

    def list_customer_reviews_for_console_tenant(
        self, *, user, tenant_id: UUID, customer_id: UUID
    ):
        """The reviews one person wrote about this business, newest first."""
        from reviews.models import Review

        tenant = self.dal.get_tenant_for_console(tenant_id=tenant_id)
        if tenant is None:
            raise TenantNotFoundException()
        self._assert_console_tenant_owner(user=user, tenant=tenant)
        return (
            Review.objects.filter(tenant_id=tenant_id, customer_id=customer_id)
            .select_related("customer", "menu_item", "order")
            .order_by("-created_at")
        )

    @staticmethod
    def _assert_console_tenant_owner(*, user, tenant) -> None:
        """Owner-level console access: the tenant's (not suspended) owner, or
        a platform superuser — the same rule as the rest of the console."""
        from access.authorization.tenant_access import TenantOwnerChecker

        if not TenantOwnerChecker().is_owner(user=user, tenant_id=tenant.id):
            raise NotTenantOwnerException()

    # ------------------------------------------------------------------
    # Discount validation
    # ------------------------------------------------------------------

    def validate_discount(
        self, *, branch_id: int, discount_code: str, subtotal: Optional[Decimal] = None
    ) -> dict:
        branch = self._get_active_branch(branch_id)

        if not discount_code:
            raise InvalidDiscountCodeException("Discount code is required.")

        discount_amount = self._resolve_discount(branch.tenant, discount_code)

        return {
            "valid": True,
            "discount_code": discount_code,
            "discount_amount": discount_amount,
        }

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    def _get_active_branch(self, branch_id: int):
        branch = self.dal.get_active_branch(branch_id)
        if branch is None:
            raise BranchNotFoundException()
        return branch

    def _validate_order_type_requirements(self, order_type, validated_data):
        if order_type == OrderType.DELIVERY and not validated_data.get("delivery_address"):
            raise DeliveryAddressRequiredException()
        if order_type == OrderType.DINE_IN and not (
            validated_data.get("table_number") or validated_data.get("table_id")
        ):
            raise TableNumberRequiredException()

    @staticmethod
    def _table_fields(branch, order_type, validated_data) -> dict:
        """The table a dine-in order is for: a floor plan table (by id, or the
        one whose code is the given number) and its code."""
        if order_type != OrderType.DINE_IN:
            return {"table_number": validated_data.get("table_number") or None, "floor_table": None, "table_code": ""}
        from floorplans.services.tables import table_for_order

        table, code, number = table_for_order(
            branch, table_id=validated_data.get("table_id"), table_number=validated_data.get("table_number")
        )
        return {"table_number": number, "floor_table": table, "table_code": code}

    def _validate_branch_checkout(self, branch, *, order_type: str, payment_method: str) -> None:
        if not branch.ordering_enabled:
            raise OrderingDisabledException()

        order_type_rules = {
            OrderType.DELIVERY: branch.delivery_enabled,
            OrderType.PICKUP: branch.pickup_enabled,
            OrderType.DINE_IN: branch.table_ordering_enabled,
        }
        if not order_type_rules.get(order_type, False):
            raise OrderTypeNotEnabledException(
                f"Order type '{order_type}' is not enabled for this branch."
            )

        payment_rules = {
            PaymentMethod.CASH: branch.cash_payment_enabled,
            PaymentMethod.CARD: branch.card_payment_enabled,
            PaymentMethod.ONLINE: branch.online_payment_enabled,
            PaymentMethod.WALLET: branch.wallet_payment_enabled,
        }
        if payment_method in METHODS_WITHOUT_GATEWAY or not payment_rules.get(payment_method, False):
            raise PaymentMethodNotEnabledException(
                f"Payment method '{payment_method}' is not enabled for this branch."
            )

        if (
            order_type == OrderType.DELIVERY
            and payment_method == PaymentMethod.CASH
            and not branch.cash_on_delivery_enabled
        ):
            raise CashOnDeliveryNotEnabledException()

    def _validate_minimum_order(self, branch, subtotal: Decimal) -> None:
        minimum = branch.minimum_order_amount
        if minimum is not None and subtotal < Decimal(str(minimum)):
            raise MinimumOrderNotMetException(
                f"Minimum order amount is {minimum}."
            )

    def _resolve_delivery_address_snapshot(self, customer, address_data: dict, branch):
        snapshot = self.address_domain.resolve_checkout_snapshot(
            user=customer,
            branch=branch,
            delivery_data=address_data,
        )
        return self.dal.create_delivery_address(**snapshot)

    def _load_and_validate_menu_items(self, tenant, items_data):
        ids = [item["menu_item_id"] for item in items_data]
        menu_items = self.dal.get_menu_items_by_ids(ids)
        menu_items_by_id = {mi.id: mi for mi in menu_items}

        for item_id in ids:
            menu_item = menu_items_by_id.get(item_id)
            if menu_item is None:
                raise MenuItemNotFoundException(
                    f"Menu item {item_id} not found."
                )
            if not (menu_item.is_active and menu_item.category.is_active):
                raise MenuItemNotFoundException(
                    f"Menu item {item_id} not found or inactive."
                )
            if not menu_item.available:
                raise MenuItemUnavailableException(
                    f"Menu item {item_id} is unavailable for ordering."
                )
            if menu_item.branch.tenant_id != tenant.id:
                raise MenuItemNotInTenantException(
                    f"Menu item {item_id} does not belong to this tenant."
                )

        return menu_items_by_id

    @staticmethod
    def _validate_items_on_branch(branch, menu_items_by_id) -> None:
        """Each branch has its own menu and prices."""
        for item_id, menu_item in menu_items_by_id.items():
            if menu_item.branch_id != branch.id:
                raise MenuItemNotFoundException(
                    f"Menu item {item_id} is not on this branch's menu."
                )

    def _validate_item_extras(self, menu_item_id: int, extra_ids: list):
        if not extra_ids:
            return []

        links = self.dal.get_extra_links_for_item(menu_item_id, extra_ids)
        links_by_extra_id = {link.extra_id: link for link in links}

        missing = set(extra_ids) - set(links_by_extra_id.keys())
        if missing:
            raise ExtraNotAvailableException(
                f"Extras {sorted(missing)} are not available for this item."
            )

        # The same extra twice = two of it.
        return [
            (links_by_extra_id[extra_id], quantity) for extra_id, quantity in Counter(extra_ids).items()
        ]

    def _validate_extra_groups(self, menu_item, extras) -> None:
        """The rules the item page applies (required, one only, at least, at
        most), so no other way of ordering can skip the size."""
        groups = self.dal.get_extra_groups_for_item(menu_item.id)
        if not groups:
            return
        available = self.dal.count_available_extras_by_group(menu_item.id)
        for group in groups:
            options = available.get(group.id, 0)
            if not options:
                continue  # nothing left to choose from: it cannot be a must
            count = sum(quantity for link, quantity in extras if link.extra.group_id == group.id)
            least = max(group.min_selection, 1 if group.required else 0)
            least = min(least, options)
            most = 1 if group.selection_type == "single" else group.max_selection
            if count < least:
                raise ExtraSelectionException(f"'{menu_item.name}': choose at least {least} from '{group.name}'.")
            if most and count > most:
                raise ExtraSelectionException(f"'{menu_item.name}': choose at most {most} from '{group.name}'.")

    def _create_items_and_extras(self, order, items_data, menu_items_by_id) -> Decimal:
        subtotal = Decimal("0")
        pending_extras: list[OrderItemExtra] = []

        for item_data in items_data:
            menu_item = menu_items_by_id[item_data["menu_item_id"]]

            extras = self._validate_item_extras(
                menu_item.id, item_data.get("extras", [])
            )
            self._validate_extra_groups(menu_item, extras)
            extras_total = sum((link.price * quantity for link, quantity in extras), Decimal("0"))
            # What the menu shows: the discounted price, extras on every unit.
            unit_price = compute_discounted_price(menu_item.price, menu_item.discount)
            if unit_price is None:
                unit_price = menu_item.price
            item_total = (unit_price + extras_total) * item_data["quantity"]

            order_item = self.dal.create_order_item(
                order,
                menu_item=menu_item,
                name=menu_item.name,
                image=getattr(menu_item, "image", "") or "",
                quantity=item_data["quantity"],
                unit_price=unit_price,
                list_unit_price=menu_item.price,
                total_price=item_total,
                notes=item_data.get("notes", ""),
                prep_minutes=menu_item.preparation_time,
            )

            for link, quantity in extras:
                pending_extras.append(
                    OrderItemExtra(
                        order_item=order_item,
                        extra_id=link.extra_id,
                        name=link.extra.name,
                        price=link.price,
                        quantity=quantity,
                    )
                )

            subtotal += item_total

        if pending_extras:
            self.dal.bulk_create_order_item_extras(pending_extras)

        return subtotal

    def _apply_totals(
        self, order, tenant, order_type, subtotal: Decimal, discount_amount: Decimal
    ) -> None:
        tax_amount = self._round(subtotal * (tenant.tax_percentage / Decimal("100")))

        service_charge = Decimal("0")
        if order_type == OrderType.DINE_IN:
            service_charge_pct = tenant.service_charge_percentage or Decimal("0")
            service_charge = self._round(
                subtotal * (service_charge_pct / Decimal("100")))

        total_amount = subtotal - discount_amount + tax_amount + service_charge

        self.dal.update_order_fields(
            order,
            subtotal=subtotal,
            discount_amount=discount_amount,
            tax=tax_amount,
            service_charge=service_charge,
            total=total_amount,
        )

    def _resolve_discount(self, tenant, discount_code: str) -> Decimal:
        if not discount_code:
            return Decimal("0")

        discount = self.dal.get_discount_by_code(tenant.id, discount_code)
        if discount is None:
            raise InvalidDiscountCodeException(
                f"Discount code '{discount_code}' is invalid or expired."
            )
        return Decimal("0")

    def _generate_order_number(self) -> str:
        prefix = f"ORD-{datetime.now():%Y%m%d}"
        for _ in range(5):
            candidate = f"{prefix}-{uuid.uuid4().hex[:6].upper()}"
            if not self.dal.order_number_exists(candidate):
                return candidate
        return f"{prefix}-{uuid.uuid4().hex.upper()}"

    @staticmethod
    def _round(value: Decimal) -> Decimal:
        return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
