"""Orders taken by staff in the console (see orders/services/staff_orders.py).

POST /orders/console-orders/tenants/<t>/branches/<b>/take/         new order (orders.create)
GET  /orders/console-orders/tenants/<t>/branches/<b>/find-customer/?phone=  account by phone (orders.create)
GET  /orders/console-orders/<order>/                                one order (orders.view)
POST /orders/console-orders/<order>/items/                          add items (orders.edit)
POST /orders/console-orders/<order>/paid/                           paid in person (payments.process)
POST /orders/console-orders/<order>/payments/                       part or split payments (payments.process)
GET  /orders/console-orders/tenants/<t>/refunds-due/[?branch_id=]     cancelled orders whose money still has to go back (orders.view)
POST /orders/console-orders/<order>/refunds/                        money back: all, dishes or an amount (payments.refund)
"""
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.api.serializers.request.orders import (
    OrderPaymentsRequestSerializer,
    OrderRefundRequestSerializer,
    StaffOrderItemsRequestSerializer,
    StaffOrderPaidRequestSerializer,
    StaffOrderRequestSerializer,
)
from orders.api.serializers.response import OrderResponseSerializer
from orders.api.serializers.response.orders import _person_name
from orders.services import payments, refunds_due, staff_orders
from orders.services.idempotency import once

TAGS = ["Orders - Console"]


@extend_schema(tags=TAGS, summary="Take an order (waiter / cashier)", request=StaffOrderRequestSerializer,
               responses={201: OrderResponseSerializer})
class StaffTakeOrderView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, tenant_id, branch_id):
        body = StaffOrderRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        order = once(
            action="take", actor=request.user, key=body.validated_data["idempotency_key"],
            payload={"branch": str(branch_id), **request.data},
            run=lambda: staff_orders.take_order(user=request.user, tenant_id=tenant_id, branch_id=branch_id,
                                                data=dict(body.validated_data)),
        )
        return Response(OrderResponseSerializer(order).data, status=status.HTTP_201_CREATED)


@extend_schema(tags=TAGS, summary="Find a customer account by phone (for a staff order)")
class StaffFindCustomerView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, branch_id):
        found = staff_orders.find_customer(user=request.user, tenant_id=tenant_id, branch_id=branch_id,
                                           phone=request.query_params.get("phone", ""))
        return Response({"customer": found})


class ConsoleOrderDetailResponseSerializer(OrderResponseSerializer):
    status_history = serializers.SerializerMethodField()
    payments = serializers.SerializerMethodField()
    refunds = serializers.SerializerMethodField()
    can_refund = serializers.SerializerMethodField(help_text="Whether the person asking may give refunds at this branch.")

    def get_can_refund(self, obj) -> bool:
        return payments.may_refund(self.context["user"], obj.branch)

    def get_payments(self, obj):
        back: dict = {}
        for refund in obj.refunds.all():
            for part in refund.parts.all():
                back[part.payment_id] = back.get(part.payment_id, 0) + part.amount
        return [
            {
                "id": str(p.id), "method": p.method, "amount": str(p.amount),
                "refunded_amount": str(back.get(p.id, 0)), "paid_at": p.paid_at, "estimated": p.estimated,
                "reference": p.reference, "recorded_by_name": _person_name(p.recorded_by),
            }
            for p in obj.payments.all()
        ]

    def get_refunds(self, obj):
        return [
            {
                "id": str(r.id), "amount": str(r.amount), "reason": r.reason, "note": r.note,
                "refunded_at": r.refunded_at, "estimated": r.estimated, "refunded_by_name": _person_name(r.refunded_by),
                "lines": [
                    {"item_id": line.order_item_id, "name": line.order_item.name, "quantity": line.quantity,
                     "amount": str(line.amount)}
                    for line in r.lines.all()
                ],
                # moved: the system itself returned this money (to the Samoon
                # wallet). Otherwise it is a record only: there is no link to
                # a card terminal or bank, staff give the money back by hand.
                "parts": [
                    {"method": p.method, "amount": str(p.amount), "moved": p.wallet_transaction_id is not None}
                    for p in r.parts.all()
                ],
            }
            for r in obj.refunds.all()
        ]

    def to_representation(self, obj):
        data = super().to_representation(obj)
        refunded: dict = {}
        for refund in obj.refunds.all():
            for line in refund.lines.all():
                refunded[line.order_item_id] = refunded.get(line.order_item_id, 0) + line.quantity
        # Refunds name the line; customers' answers never carry this number.
        for line, item in zip(obj.items.all(), data["items"]):
            item["line_id"] = line.id
            item["refunded_quantity"] = refunded.get(line.id, 0)
        return data

    def get_status_history(self, obj):
        return [{"status": h.status, "timestamp": h.timestamp, "note": h.note} for h in obj.status_history.all()]

    class Meta(OrderResponseSerializer.Meta):
        fields = [*OrderResponseSerializer.Meta.fields, "status_history", "payments", "refunds", "can_refund"]


@extend_schema(tags=TAGS, summary="One order (console)", responses={200: ConsoleOrderDetailResponseSerializer})
class ConsoleOrderDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, order_id):
        order = staff_orders.console_order(user=request.user, order_id=order_id)
        return Response(ConsoleOrderDetailResponseSerializer(order, context={"user": request.user}).data)


@extend_schema(tags=TAGS, summary="Add items to an open order", request=StaffOrderItemsRequestSerializer,
               responses={200: OrderResponseSerializer})
class StaffOrderItemsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, order_id):
        body = StaffOrderItemsRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        order = once(
            action="items", actor=request.user, key=body.validated_data["idempotency_key"],
            payload={"order": str(order_id), **request.data},
            run=lambda: staff_orders.add_items(user=request.user, order_id=order_id,
                                               items_data=body.validated_data["items"]),
        )
        return Response(OrderResponseSerializer(order).data)


@extend_schema(tags=TAGS, summary="Mark an order paid in person", request=StaffOrderPaidRequestSerializer,
               responses={200: OrderResponseSerializer})
class StaffOrderPaidView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, order_id):
        body = StaffOrderPaidRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        order = staff_orders.mark_paid(user=request.user, order_id=order_id,
                                       payment_method=body.validated_data.get("payment_method"))
        return Response(OrderResponseSerializer(order).data)


@extend_schema(tags=TAGS, summary="Take one or more payments (cash, card)", request=OrderPaymentsRequestSerializer,
               responses={200: ConsoleOrderDetailResponseSerializer})
class StaffOrderPaymentsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, order_id):
        body = OrderPaymentsRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        order = once(
            action="pay", actor=request.user, key=body.validated_data["idempotency_key"],
            payload={"order": str(order_id), **request.data},
            run=lambda: payments.take_payments(user=request.user, order_id=order_id,
                                               rows=body.validated_data["payments"]),
        )
        return Response(ConsoleOrderDetailResponseSerializer(order, context={"user": request.user}).data)


@extend_schema(tags=TAGS, summary="Cancelled orders whose money still has to go back")
class RefundsDueView(APIView):
    """Totals by currency and branch, and who may give it back. The orders
    themselves: the console order list with ``?refund_due=1``."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id):
        return Response(refunds_due.summary(
            user=request.user, tenant_id=tenant_id, branch_id=request.query_params.get("branch_id") or None))


@extend_schema(tags=TAGS, summary="Give money back", request=OrderRefundRequestSerializer,
               responses={200: ConsoleOrderDetailResponseSerializer})
class StaffOrderRefundsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, order_id):
        body = OrderRefundRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        data = body.validated_data
        what = {"reason": data["reason"], "items": data.get("items"), "amount": data.get("amount")}
        if data["preview"]:
            amount = payments.preview_refund(user=request.user, order_id=order_id, **what)
            return Response({"amount": str(amount)})
        order = once(
            action="refund", actor=request.user, key=data["idempotency_key"],
            payload={"order": str(order_id), **request.data},
            run=lambda: payments.refund(user=request.user, order_id=order_id, note=data["note"],
                                        method=data.get("method"), **what),
        )
        return Response(ConsoleOrderDetailResponseSerializer(order, context={"user": request.user}).data)


@extend_schema(tags=TAGS, summary="Kitchen display queue (accepted, preparing, ready)")
class KitchenQueueView(APIView):
    """GET /orders/console-orders/tenants/<t>/branches/<b>/kitchen/ (kitchen.view or orders.view)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, branch_id):
        from orders.services.kitchen import kitchen_queue

        return Response(kitchen_queue(user=request.user, tenant_id=tenant_id, branch_id=branch_id))


class KitchenItemStepRequestSerializer(serializers.Serializer):
    item_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), min_length=1, max_length=100)
    step = serializers.ChoiceField(choices=["start", "ready", "reset"])


@extend_schema(tags=TAGS, summary="Start, finish or reset dishes on the kitchen screen",
               request=KitchenItemStepRequestSerializer)
class KitchenItemStepView(APIView):
    """POST /orders/console-orders/tenants/<t>/branches/<b>/kitchen/items/ (kitchen.manage or orders.manage).

    Returns the queue as GET kitchen/ does.
    """

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, tenant_id, branch_id):
        from orders.services.kitchen import kitchen_item_step

        body = KitchenItemStepRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        return Response(kitchen_item_step(
            user=request.user, tenant_id=tenant_id, branch_id=branch_id,
            item_ids=body.validated_data["item_ids"], step=body.validated_data["step"],
        ))


class KitchenSettingsRequestSerializer(serializers.Serializer):
    timing_enabled = serializers.BooleanField(required=False)
    batch_alerts_enabled = serializers.BooleanField(required=False)
    batch_window_minutes = serializers.IntegerField(required=False, min_value=1, max_value=10)
    default_prep_minutes = serializers.IntegerField(required=False, min_value=1, max_value=180)


@extend_schema(tags=TAGS, summary="Kitchen display settings of a branch", request=KitchenSettingsRequestSerializer)
class KitchenSettingsView(APIView):
    """GET (kitchen.view or orders.view) / PATCH (kitchen.manage)
    /orders/console-orders/tenants/<t>/branches/<b>/kitchen/settings/."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, branch_id):
        from orders.services.kitchen import get_kitchen_settings

        return Response(get_kitchen_settings(user=request.user, tenant_id=tenant_id, branch_id=branch_id))

    def patch(self, request, tenant_id, branch_id):
        from orders.services.kitchen import update_kitchen_settings

        body = KitchenSettingsRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        return Response(update_kitchen_settings(
            user=request.user, tenant_id=tenant_id, branch_id=branch_id, data=dict(body.validated_data),
        ))


class LiveBoardView(APIView):
    """GET /orders/console-orders/tenants/<t>/branches/<b>/live/ (operations.view)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, branch_id):
        from orders.services.live_board import live_board

        return Response(live_board(user=request.user, tenant_id=tenant_id, branch_id=branch_id))
