"""Orders taken by staff in the console (see orders/services/staff_orders.py).

POST /orders/console-orders/tenants/<t>/branches/<b>/take/         new order (orders.create)
GET  /orders/console-orders/tenants/<t>/branches/<b>/find-customer/?phone=  account by phone (orders.create)
GET  /orders/console-orders/<order>/                                one order (orders.view)
POST /orders/console-orders/<order>/items/                          add items (orders.edit)
POST /orders/console-orders/<order>/paid/                           paid in person (payments.process)
"""
from drf_spectacular.utils import extend_schema
from rest_framework import permissions, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from orders.api.serializers.request.orders import (
    StaffOrderItemsRequestSerializer,
    StaffOrderPaidRequestSerializer,
    StaffOrderRequestSerializer,
)
from orders.api.serializers.response import OrderResponseSerializer
from orders.services import staff_orders

TAGS = ["Orders - Console"]


@extend_schema(tags=TAGS, summary="Take an order (waiter / cashier)", request=StaffOrderRequestSerializer,
               responses={201: OrderResponseSerializer})
class StaffTakeOrderView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, tenant_id, branch_id):
        body = StaffOrderRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        order = staff_orders.take_order(user=request.user, tenant_id=tenant_id, branch_id=branch_id,
                                        data=dict(body.validated_data))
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

    def get_status_history(self, obj):
        return [{"status": h.status, "timestamp": h.timestamp, "note": h.note} for h in obj.status_history.all()]

    class Meta(OrderResponseSerializer.Meta):
        fields = [*OrderResponseSerializer.Meta.fields, "status_history"]


@extend_schema(tags=TAGS, summary="One order (console)", responses={200: ConsoleOrderDetailResponseSerializer})
class ConsoleOrderDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, order_id):
        order = staff_orders.console_order(user=request.user, order_id=order_id)
        return Response(ConsoleOrderDetailResponseSerializer(order).data)


@extend_schema(tags=TAGS, summary="Add items to an open order", request=StaffOrderItemsRequestSerializer,
               responses={200: OrderResponseSerializer})
class StaffOrderItemsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, order_id):
        body = StaffOrderItemsRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        order = staff_orders.add_items(user=request.user, order_id=order_id, items_data=body.validated_data["items"])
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
