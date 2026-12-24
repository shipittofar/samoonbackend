# orders/api/views.py
from rest_framework import generics, permissions
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView
from drf_spectacular.utils import OpenApiParameter, extend_schema

from orders.services import OrdersBusinessLogicLayer
from orders.services.idempotency import once
from orders.api.serializers.request import (
    CreateOrderRequestSerializer,
    UpdateOrderRequestSerializer,
    UpdateOrderStatusRequestSerializer,
    ValidateDiscountRequestSerializer,
)
from orders.api.serializers.response import (
    ConsoleCustomerDetailResponseSerializer,
    ConsoleCustomerResponseSerializer,
    OrderListItemResponseSerializer,
    OrderResponseSerializer,
    PendingCountResponseSerializer,
    ValidateDiscountResponseSerializer,
)


class OrderConsolePagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100



@extend_schema(
    tags=["Orders - Orders"],
    summary="List & Create Orders",
    description="List all orders belonging to the authenticated customer or create a new order.",
)
class OrderListCreateView(generics.ListCreateAPIView):
    """
    GET  /orders/  -> list orders belonging to the logged-in customer.
    POST /orders/  -> create a new order for the logged-in customer.
    """

    permission_classes = [permissions.IsAuthenticated]
    bll_class = OrdersBusinessLogicLayer

    def get_bll(self) -> OrdersBusinessLogicLayer:
        return self.bll_class()

    def get_serializer_class(self):
        if self.request.method == "POST":
            return CreateOrderRequestSerializer
        return OrderListItemResponseSerializer

    def get_queryset(self):
        return self.get_bll().list_orders_for_customer(self.request.user)

    def create(self, request, *args, **kwargs):
        serializer = CreateOrderRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        order = once(
            action="order", actor=request.user, key=serializer.validated_data["idempotency_key"],
            payload=dict(request.data),
            run=lambda: self.get_bll().create_order(
                customer=request.user,
                validated_data=dict(serializer.validated_data),
            ),
        )

        return Response(OrderResponseSerializer(order).data, status=201)


@extend_schema(
    tags=["Orders - Orders"],
    summary="Retrieve & Update Order",
    description="Retrieve a specific order or update it while it is still pending.",
)
class OrderDetailView(generics.RetrieveUpdateAPIView):
    """
    GET   /orders/{public_id}/  -> retrieve a single order.
    PATCH /orders/{public_id}/  -> edit an order (only while still pending).
    """

    permission_classes = [permissions.IsAuthenticated]
    lookup_field = "public_id"
    bll_class = OrdersBusinessLogicLayer

    def get_bll(self) -> OrdersBusinessLogicLayer:
        return self.bll_class()

    def get_serializer_class(self):
        if self.request.method in ("PUT", "PATCH"):
            return UpdateOrderRequestSerializer
        return OrderResponseSerializer

    def get_object(self):
        return self.get_bll().get_order_detail(
            customer=self.request.user,
            public_id=self.kwargs["public_id"],
        )

    def update(self, request, *args, **kwargs):
        serializer = UpdateOrderRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        order = self.get_bll().update_order(
            customer=request.user,
            public_id=self.kwargs["public_id"],
            validated_data=dict(serializer.validated_data),
        )

        return Response(OrderResponseSerializer(order).data, status=200)


@extend_schema(
    tags=["Orders - Orders"],
    summary="Cancel Order",
    description="Cancel an order that belongs to the authenticated customer while it is still cancellable.",
)
class OrderCancelView(APIView):
    """
    POST /orders/{public_id}/cancel/ -> cancel an order belonging to the
    logged-in customer, while it is still in a cancellable state.
    """

    permission_classes = [permissions.IsAuthenticated]
    bll_class = OrdersBusinessLogicLayer

    def get_bll(self) -> OrdersBusinessLogicLayer:
        return self.bll_class()

    @extend_schema(
        tags=["Orders - Orders"],
        summary="Cancel Order",
        description="Cancel an order that belongs to the authenticated customer while it is still cancellable.",
    )
    def post(self, request, public_id, *args, **kwargs):
        order = self.get_bll().cancel_order(customer=request.user, public_id=public_id)
        return Response(OrderResponseSerializer(order).data, status=200)


@extend_schema(
    tags=["Orders - Orders"],
    summary="Update Order Status",
    description="Update the status of an order. Owner, platform superuser, or staff of that branch with orders.manage (orders.cancel to cancel).",
)
class OrderStatusUpdateView(APIView):
    """
    PATCH /orders/{public_id}/status/ -> update the order status.
    The owner, a platform superuser, or staff of the order's branch with
    orders.manage (orders.cancel to cancel).
    """

    permission_classes = [permissions.IsAuthenticated]
    bll_class = OrdersBusinessLogicLayer

    def get_bll(self) -> OrdersBusinessLogicLayer:
        return self.bll_class()

    @extend_schema(
        tags=["Orders - Orders"],
        summary="Update Order Status",
        description="Update the status of an order. Owner, platform superuser, or staff of that branch with orders.manage (orders.cancel to cancel).",
    )
    def patch(self, request, public_id, *args, **kwargs):
        serializer = UpdateOrderStatusRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        order = self.get_bll().update_order_status(
            user=request.user,
            public_id=public_id,
            new_status=serializer.validated_data["status"],
        )

        return Response(OrderResponseSerializer(order).data, status=200)


@extend_schema(
    tags=["Orders - Console"],
    summary="Console Orders List (all branches)",
    description=(
        "List all orders across every branch of a tenant. "
        "The owner and platform superusers see every branch; staff see only "
        "the branches where they hold orders.view."
    ),
    parameters=[
        OpenApiParameter(
            name="branch_id",
            type=str,
            description="Optional branch UUID to narrow results to one branch.",
        ),
        OpenApiParameter(
            name="status",
            type=str,
            description="Optional order status filter.",
        ),
        OpenApiParameter(
            name="search",
            type=str,
            description="Optional search term matched against order number or customer contact.",
        ),
        OpenApiParameter(
            name="page",
            type=int,
            description="Page number for pagination.",
        ),
        OpenApiParameter(
            name="page_size",
            type=int,
            description="Number of results per page.",
        ),
    ],
)
class ConsoleTenantOrdersListView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = OrderListItemResponseSerializer
    pagination_class = OrderConsolePagination

    bll_class = OrdersBusinessLogicLayer

    def get_bll(self):
        return self.bll_class()

    def get_queryset(self):
        branch_id = self.request.query_params.get("branch_id")
        return self.get_bll().list_orders_for_console_tenant(
            user=self.request.user,
            tenant_id=self.kwargs["tenant_id"],
            branch_id=branch_id or None,
            status=self.request.query_params.get("status") or None,
            search=self.request.query_params.get("search") or None,
            customer_id=self.request.query_params.get("customer") or None,
            refund_due=self.request.query_params.get("refund_due") == "1",
        )


@extend_schema(
    tags=["Orders - Console"],
    summary="Console customers list",
    description=(
        "List distinct customer users associated with a tenant through orders "
        "or reservations. Optional `branch_id` narrows the list to one branch "
        "of that tenant. Guest (null-customer) activity is excluded. "
        "Only the tenant owner (or a platform superuser) can access. "
        "Sorted by last activity (order or reservation created_at) descending."
    ),
    parameters=[
        OpenApiParameter(
            name="branch_id",
            type=str,
            description=(
                "Optional branch UUID. Must belong to the tenant in the path. "
                "When omitted, customers from all tenant branches are returned."
            ),
        ),
        OpenApiParameter(
            name="search",
            type=str,
            description=(
                "Optional search matched against email, phone_number, "
                "first_name, last_name, or concatenated full name."
            ),
        ),
        OpenApiParameter(
            name="page",
            type=int,
            description="Page number for pagination.",
        ),
        OpenApiParameter(
            name="page_size",
            type=int,
            description="Number of results per page.",
        ),
    ],
    responses={200: ConsoleCustomerResponseSerializer(many=True)},
)
class ConsoleTenantCustomersListView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = ConsoleCustomerResponseSerializer
    pagination_class = OrderConsolePagination

    bll_class = OrdersBusinessLogicLayer

    def get_bll(self):
        return self.bll_class()

    def get_queryset(self):
        branch_id = self.request.query_params.get("branch_id")
        return self.get_bll().list_customers_for_console_tenant(
            user=self.request.user,
            tenant_id=self.kwargs["tenant_id"],
            branch_id=branch_id or None,
            search=self.request.query_params.get("search") or None,
        )


@extend_schema(
    tags=["Orders - Console"],
    summary="Console customer profile",
    description=(
        "One customer's identity and activity at this business only: counts, "
        "spending, first and last activity, and a row per branch. Same access "
        "as the customer list. 404 when they never ordered or booked here. "
        "Their orders and reservations: `?customer=` on the console lists."
    ),
    responses={200: ConsoleCustomerDetailResponseSerializer},
)
class ConsoleTenantCustomerDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, customer_id, *args, **kwargs):
        customer = OrdersBusinessLogicLayer().get_customer_for_console_tenant(
            user=request.user, tenant_id=tenant_id, customer_id=customer_id
        )
        return Response(ConsoleCustomerDetailResponseSerializer(customer).data)


@extend_schema(
    tags=["Orders - Console"],
    summary="Reviews one customer wrote about this business",
)
class ConsoleTenantCustomerReviewsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, customer_id, *args, **kwargs):
        from reviews.services import item_review_dict

        reviews = OrdersBusinessLogicLayer().list_customer_reviews_for_console_tenant(
            user=request.user, tenant_id=tenant_id, customer_id=customer_id
        )
        return Response([
            {
                **item_review_dict(review),
                "menu_item_name": review.menu_item.name if review.menu_item else None,
                "order_number": review.order.order_number if review.order else None,
            }
            for review in reviews
        ])


@extend_schema(
    tags=["Orders - Console"],
    summary="Console Orders List",
    description="List all orders for a branch. Owner, platform superuser, or staff with orders.view at that branch.",
)
class ConsoleOrderListView(generics.ListAPIView):
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = OrderListItemResponseSerializer
    pagination_class = OrderConsolePagination

    bll_class = OrdersBusinessLogicLayer

    def get_bll(self):
        return self.bll_class()

    def get_queryset(self):
        orders = self.get_bll().list_orders_for_console(
            user=self.request.user,
            tenant_id=self.kwargs["tenant_id"],
            branch_id=self.kwargs["branch_id"],
        )
        if self.request.query_params.get("refund_due") == "1":
            from orders.services.refunds_due import REFUND_DUE

            orders = orders.filter(REFUND_DUE)
        return orders


@extend_schema(
    tags=["Orders - Console"],
    summary="Console pending order count",
    description=(
        "Authoritative pending-order count for a tenant branch. "
        "Restricted to the tenant owner or staff with orders.view "
        "at that branch. Pending means status='pending' only."
    ),
    responses={200: PendingCountResponseSerializer},
)
class ConsolePendingOrderCountView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    bll_class = OrdersBusinessLogicLayer

    def get_bll(self):
        return self.bll_class()

    def get(self, request, tenant_id, branch_id, *args, **kwargs):
        count = self.get_bll().get_pending_order_count(
            user=request.user,
            tenant_id=tenant_id,
            branch_id=branch_id,
        )
        return Response(PendingCountResponseSerializer({"count": count}).data)


@extend_schema(
    tags=["Orders - Orders"],
    summary="Validate Discount Code",
    description="Check whether a discount code is valid for a given tenant without creating an order.",
)
class ValidateDiscountView(APIView):
    """
    POST /orders/validate-discount/ -> check whether a discount code is
    usable for a given tenant, without creating an order.
    """

    permission_classes = [permissions.IsAuthenticated]
    bll_class = OrdersBusinessLogicLayer

    def get_bll(self) -> OrdersBusinessLogicLayer:
        return self.bll_class()

    @extend_schema(
        tags=["Orders - Orders"],
        summary="Validate Discount Code",
        description="Check whether a discount code is valid for a given tenant without creating an order.",
    )
    def post(self, request, *args, **kwargs):
        serializer = ValidateDiscountRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        result = self.get_bll().validate_discount(
            branch_id=serializer.validated_data["branch_id"],
            discount_code=serializer.validated_data["discount_code"],
            subtotal=serializer.validated_data.get("subtotal"),
        )

        return Response(ValidateDiscountResponseSerializer(result).data, status=200)
