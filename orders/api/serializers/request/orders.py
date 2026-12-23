# orders/api/serializers/request.py
from datetime import timedelta
from decimal import Decimal

from django.utils import timezone
from rest_framework import serializers

from orders.models import OrderStatus, OrderType, PaymentMethod, RefundReason


class OrderItemRequestSerializer(serializers.Serializer):
    menu_item_id = serializers.UUIDField()
    quantity = serializers.IntegerField(min_value=1)
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    extras = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        default=list,
    )


class DeliveryAddressRequestSerializer(serializers.Serializer):
    """
    Checkout delivery address payload.

    Accept either:
    - `address_id` (UUID or legacy integer string) referencing the user address book, OR
    - inline address fields for guest / one-off delivery.

    If both are supplied, `address_id` wins. Override fields (delivery_notes,
    building_number, unit, floor) may be supplied alongside address_id.
    """

    address_id = serializers.CharField(required=False, allow_null=True, allow_blank=True)

    # Legacy inline field names (backward compatible)
    label = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    street = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    city = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    state = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    zip = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    lat = serializers.FloatField(required=False, allow_null=True)
    lng = serializers.FloatField(required=False, allow_null=True)

    # New inline field names
    title = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    first_name = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    last_name = serializers.CharField(max_length=64, required=False, allow_blank=True, default="")
    company = serializers.CharField(max_length=128, required=False, allow_blank=True, default="")
    phone = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    country_code = serializers.CharField(max_length=5, required=False, allow_blank=True, default="")
    country = serializers.CharField(max_length=2, required=False, allow_blank=True, default="")
    province = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    district = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    building_number = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    unit = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    floor = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    postal_code = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    latitude = serializers.FloatField(required=False, allow_null=True)
    longitude = serializers.FloatField(required=False, allow_null=True)
    delivery_notes = serializers.CharField(required=False, allow_blank=True, default="")

    def validate(self, attrs):
        raw_id = attrs.get("address_id")
        if raw_id:
            attrs["address_id"] = self._normalize_address_id(raw_id)
            return attrs

        street = attrs.get("street")
        city = attrs.get("city")
        if not (street and city):
            raise serializers.ValidationError(
                "Provide either 'address_id' or inline address fields including street and city."
            )
        return attrs

    @staticmethod
    def _normalize_address_id(raw_id: str):
        value = str(raw_id).strip()
        if value.isdigit():
            return int(value)
        return value


class OrderRequestSerializerBase(serializers.Serializer):
    """
    Shared shape for both order creation and order editing (reorder).
    """

    branch_id = serializers.UUIDField()
    items = OrderItemRequestSerializer(many=True)
    order_type = serializers.ChoiceField(choices=OrderType.choices)
    payment_method = serializers.ChoiceField(choices=PaymentMethod.choices)
    # The currency the customer viewed prices in (recorded on the order with
    # the rates used; the order is still charged in the business currency).
    display_currency = serializers.CharField(max_length=10, required=False, allow_blank=True)
    delivery_address = DeliveryAddressRequestSerializer(
        required=False, allow_null=True
    )
    table_number = serializers.IntegerField(
        required=False, allow_null=True, min_value=1
    )
    # A table of the branch's floor plan (its QR code carries it).
    table_id = serializers.UUIDField(required=False, allow_null=True)
    discount_code = serializers.CharField(required=False, allow_blank=True, default="")
    notes = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_items(self, items):
        if not items:
            raise serializers.ValidationError("Order must contain at least one item.")
        return items

    def validate(self, attrs):
        order_type = attrs.get("order_type")

        if order_type == OrderType.DELIVERY and not attrs.get("delivery_address"):
            raise serializers.ValidationError(
                {"delivery_address": "Required when order_type is 'delivery'."}
            )

        if order_type == OrderType.DINE_IN and not (attrs.get("table_number") or attrs.get("table_id")):
            raise serializers.ValidationError(
                {"table_number": "Required when order_type is 'dine_in'."}
            )

        return attrs


# How far ahead a customer may ask for a pickup to be ready (a day route is one day).
MAX_READY_AHEAD = timedelta(hours=12)
# A little slack for the time spent paying.
READY_AT_PAST_SLACK = timedelta(minutes=5)


class CreateOrderRequestSerializer(OrderRequestSerializerBase):
    # Made by the client for this submission: sent again, the order is not made twice.
    idempotency_key = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")
    # Pickup only: have it ready at this moment (e.g. when the customer arrives).
    ready_at = serializers.DateTimeField(required=False, allow_null=True)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        ready_at = attrs.get("ready_at")
        if ready_at is None:
            return attrs
        if attrs.get("order_type") != OrderType.PICKUP:
            raise serializers.ValidationError({"ready_at": "Only a pickup order can have a ready time."})
        now = timezone.now()
        if ready_at < now - READY_AT_PAST_SLACK:
            raise serializers.ValidationError({"ready_at": "The ready time has passed."})
        if ready_at > now + MAX_READY_AHEAD:
            raise serializers.ValidationError({"ready_at": "The ready time is too far ahead."})
        return attrs


class UpdateOrderRequestSerializer(OrderRequestSerializerBase):
    pass


class ValidateDiscountRequestSerializer(serializers.Serializer):
    branch_id = serializers.UUIDField()
    discount_code = serializers.CharField(max_length=50)
    subtotal = serializers.DecimalField(
        max_digits=18, decimal_places=2, required=False, allow_null=True
    )


class UpdateOrderStatusRequestSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=OrderStatus.choices)


class StaffOrderRequestSerializer(serializers.Serializer):
    """An order a waiter or cashier takes in the console."""

    order_type = serializers.ChoiceField(choices=["dine_in", "pickup"], default="dine_in")
    table_number = serializers.IntegerField(min_value=1, required=False, allow_null=True)
    table_id = serializers.UUIDField(required=False, allow_null=True)
    payment_method = serializers.ChoiceField(choices=["cash", "card"], default="cash")
    paid = serializers.BooleanField(default=False)
    customer_id = serializers.UUIDField(required=False, allow_null=True)
    guest_name = serializers.CharField(max_length=120, required=False, allow_blank=True, default="")
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    items = OrderItemRequestSerializer(many=True, allow_empty=False)
    # Made by the client for this submission: sent again, the order is not made twice.
    idempotency_key = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")


class StaffOrderItemsRequestSerializer(serializers.Serializer):
    items = OrderItemRequestSerializer(many=True, allow_empty=False)
    # Made by the client for this submission: sent again, the order is not made twice.
    idempotency_key = serializers.CharField(max_length=80, required=False, allow_blank=True, default="")


class StaffOrderPaidRequestSerializer(serializers.Serializer):
    payment_method = serializers.ChoiceField(choices=["cash", "card"], required=False)


class OrderPaymentRowSerializer(serializers.Serializer):
    method = serializers.ChoiceField(choices=["cash", "card"])
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, min_value=Decimal("0.01"))
    reference = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")


class OrderPaymentsRequestSerializer(serializers.Serializer):
    """Money taken in person; the key is a must, so a double tap is one payment."""

    payments = OrderPaymentRowSerializer(many=True, allow_empty=False, max_length=10)
    idempotency_key = serializers.CharField(min_length=8, max_length=80)


class RefundItemSerializer(serializers.Serializer):
    item_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1)


class OrderRefundRequestSerializer(serializers.Serializer):
    """``items`` or ``amount``, or neither for everything left. ``preview``
    only answers what would be given back."""

    reason = serializers.ChoiceField(choices=RefundReason.choices)
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")
    items = RefundItemSerializer(many=True, required=False)
    amount = serializers.DecimalField(max_digits=18, decimal_places=2, required=False, min_value=Decimal("0.01"))
    method = serializers.ChoiceField(choices=["cash", "card"], required=False)
    preview = serializers.BooleanField(default=False)
    idempotency_key = serializers.CharField(min_length=8, max_length=80, required=False)

    def validate(self, attrs):
        if attrs.get("items") and attrs.get("amount") is not None:
            raise serializers.ValidationError({"amount": "Choose items or an amount, not both."})
        if "items" in attrs and not attrs["items"]:
            raise serializers.ValidationError({"items": "Choose at least one item."})
        if not attrs["preview"]:
            if not attrs.get("idempotency_key"):
                raise serializers.ValidationError({"idempotency_key": "This field is required."})
            if attrs["reason"] == RefundReason.OTHER and not attrs["note"].strip():
                raise serializers.ValidationError({"note": "Write the reason."})
        return attrs
