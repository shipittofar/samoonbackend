from rest_framework import permissions
from rest_framework.exceptions import MethodNotAllowed
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema

from reservations.api.serializers import (
    AvailableSlotsQuerySerializer,
    AvailableTableSerializer,
    AvailableTablesQuerySerializer,
    ChangeSlotsQuerySerializer,
    ChangeTablesQuerySerializer,
    ChangeReservationRequestSerializer,
    ConsoleTableOptionSerializer,
    SetReservationTablesRequestSerializer,
    WalkInRequestSerializer,
    ConsoleReservationDetailSerializer,
    ConsoleReservationResponseSerializer,
    ConsoleReservationsQuerySerializer,
    CreateReservationRequestSerializer,
    PendingCountResponseSerializer,
    ReservationResponseSerializer,
    RescheduleReservationRequestSerializer,
    UpdateReservationDurationRequestSerializer,
    UpdateReservationStatusRequestSerializer,
)
from reservations.services import ReservationsBusinessLogicLayer, rules
from superadmin.api.permissions import IsPlatformSuperuser


class CustomerReservationPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


@extend_schema(
    methods=["GET"],
    tags=["Reservations"],
    summary="My reservations",
    description="The authenticated customer's own reservations at every business, latest first.",
    responses={200: ReservationResponseSerializer(many=True)},
)
@extend_schema(
    methods=["POST"],
    tags=["Reservations"],
    summary="Create reservation",
    description="Create a pending reservation at a branch that has reservations enabled.",
    request=CreateReservationRequestSerializer,
    responses={201: ReservationResponseSerializer},
)
class ReservationCreateView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    throttle_scope = "reservation_create"

    def get_throttles(self):
        return [ScopedRateThrottle()] if self.request.method == "POST" else []

    def get(self, request, *args, **kwargs):
        if "admin" in request.query_params:
            # A business's list is a different, permission-checked resource; never
            # answer it with the caller's personal bookings.
            raise MethodNotAllowed("GET")
        paginator = CustomerReservationPagination()
        rows = paginator.paginate_queryset(
            ReservationsBusinessLogicLayer().list_customer_reservations(customer=request.user), request, view=self
        )
        return paginator.get_paginated_response(ReservationResponseSerializer(rows, many=True).data)

    def post(self, request, *args, **kwargs):
        serializer = CreateReservationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reservation = ReservationsBusinessLogicLayer().create_reservation(
            customer=request.user,
            validated_data=dict(serializer.validated_data),
        )
        return Response(ReservationResponseSerializer(reservation).data, status=201)


@extend_schema(
    tags=["Reservations"],
    summary="Available times",
    description=(
        'Bookable local times ("19:30") of a branch on one day. ?branch_id=&date=&guests=. '
        'With &detail=1, every time of the day as {"time", "status"}: available, full or past.'
    ),
    parameters=[AvailableSlotsQuerySerializer],
    responses={200: OpenApiTypes.OBJECT},
)
class AvailableSlotsView(APIView):
    permission_classes = [permissions.AllowAny]

    def perform_authentication(self, request):
        # Public, and never looks at the user: an expired token must not turn it into a 401.
        return

    def get(self, request, *args, **kwargs):
        query = AvailableSlotsQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        return Response(
            ReservationsBusinessLogicLayer().get_available_slots(
                branch_id=data["branch_id"], day=data["date"], party_size=data["guests"], detail=data["detail"]
            )
        )


class ConsoleReservationPagination(CustomerReservationPagination):
    page_size = 50


@extend_schema(
    tags=["Reservations - Console"],
    summary="Console reservations",
    description=(
        "Reservations of the branches the caller may view (owner, or staff with "
        "reservations.view). ?branch_id=&date=|date_from=&date_to=&status=&search=&page="
    ),
    parameters=[ConsoleReservationsQuerySerializer],
    responses={200: ConsoleReservationResponseSerializer(many=True)},
)
class ConsoleReservationListView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, *args, **kwargs):
        query = ConsoleReservationsQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        qs, counts = ReservationsBusinessLogicLayer().list_console_reservations(
            user=request.user, tenant_id=tenant_id, branch_id=data.get("branch_id"), day=data.get("date"),
            date_from=data.get("date_from"), date_to=data.get("date_to"), status=data.get("status", ""), search=data.get("search", "").strip(),
        )
        paginator = ConsoleReservationPagination()
        rows = paginator.paginate_queryset(qs, request, view=self)
        response = paginator.get_paginated_response(ConsoleReservationResponseSerializer(rows, many=True).data)
        response.data["counts"] = counts
        return response


@extend_schema(
    tags=["Reservations - Console"],
    summary="Console reservation",
    responses={200: ConsoleReservationDetailSerializer},
)
class ConsoleReservationDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, reservation_id, *args, **kwargs):
        reservation = ReservationsBusinessLogicLayer().get_console_reservation(
            user=request.user, tenant_id=tenant_id, reservation_id=reservation_id
        )
        return Response(ConsoleReservationDetailSerializer(reservation).data)


@extend_schema(
    tags=["Reservations - Console"],
    summary="Change one reservation's length",
    description="Shorter, or longer when the time after it is free. reservations.manage at its branch.",
    request=UpdateReservationDurationRequestSerializer,
    responses={200: ConsoleReservationDetailSerializer},
)
class ReservationDurationView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, reservation_id, *args, **kwargs):
        serializer = UpdateReservationDurationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reservation = ReservationsBusinessLogicLayer().update_reservation_duration(
            user=request.user, reservation_id=reservation_id, minutes=serializer.validated_data["duration_minutes"]
        )
        return Response(ConsoleReservationDetailSerializer(reservation).data)


@extend_schema(tags=["Reservations - Console"], responses={200: OpenApiTypes.OBJECT})
class BranchReservationRulesView(APIView):
    """A branch's reservation rules. GET: reservations.view. PUT: settings.manage
    or branches.manage; an empty field goes back to the inherited value."""

    permission_classes = [permissions.IsAuthenticated]

    def _branch(self, request, tenant_id, branch_id, *, edit):
        return ReservationsBusinessLogicLayer().authorize_rules(
            user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=edit
        )

    def get(self, request, tenant_id, branch_id, *args, **kwargs):
        return Response(rules.branch_view(self._branch(request, tenant_id, branch_id, edit=False)))

    def put(self, request, tenant_id, branch_id, *args, **kwargs):
        branch = self._branch(request, tenant_id, branch_id, edit=True)
        return Response(rules.save_branch_rules(branch, request.data, actor=request.user))


@extend_schema(tags=["Reservations - Platform"], responses={200: OpenApiTypes.OBJECT})
class PlatformReservationRulesView(APIView):
    """Platform defaults: for every business, and per business type."""

    permission_classes = [IsPlatformSuperuser]

    def get(self, request, *args, **kwargs):
        return Response(rules.admin_view())

    def put(self, request, *args, **kwargs):
        return Response(rules.save_platform_rules(request.data, actor=request.user))


@extend_schema(
    tags=["Reservations"],
    summary="Cancel reservation",
    description="Cancel a pending or confirmed reservation owned by the authenticated customer.",
    responses={200: ReservationResponseSerializer},
)
class ReservationCancelView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, reservation_id, *args, **kwargs):
        reservation = ReservationsBusinessLogicLayer().cancel_reservation(
            customer=request.user,
            reservation_id=reservation_id,
        )
        return Response(ReservationResponseSerializer(reservation).data)


@extend_schema(
    tags=["Reservations"],
    summary="Move my reservation",
    description=(
        "Move an open reservation owned by the authenticated customer to another free time "
        "(branch local time; same day unless a date is given). The business is notified."
    ),
    request=RescheduleReservationRequestSerializer,
    responses={200: ReservationResponseSerializer},
)
class ReservationRescheduleView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, reservation_id, *args, **kwargs):
        serializer = RescheduleReservationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reservation = ReservationsBusinessLogicLayer().reschedule_reservation(
            customer=request.user,
            reservation_id=reservation_id,
            day=serializer.validated_data.get("date"),
            at=serializer.validated_data["time"],
        )
        return Response(ReservationResponseSerializer(reservation).data)


@extend_schema(
    tags=["Reservations - Console"],
    summary="Update reservation status",
    description=(
        "Update reservation status. Restricted to the tenant owner or staff "
        "with reservations.manage at the reservation's branch."
    ),
    request=UpdateReservationStatusRequestSerializer,
    responses={200: ReservationResponseSerializer},
)
class ReservationStatusUpdateView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, reservation_id, *args, **kwargs):
        serializer = UpdateReservationStatusRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reservation = ReservationsBusinessLogicLayer().update_reservation_status(
            user=request.user,
            reservation_id=reservation_id,
            new_status=serializer.validated_data["status"],
        )
        return Response(ReservationResponseSerializer(reservation).data)


@extend_schema(
    tags=["Reservations - Console"],
    summary="Console pending reservation count",
    description=(
        "Authoritative pending-reservation count for a tenant branch. "
        "Restricted to the tenant owner or staff with reservations.view "
        "at that branch. There is no unscoped admin list. "
        "Pending means status='pending' only."
    ),
    responses={200: PendingCountResponseSerializer},
)
class ConsolePendingReservationCountView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, branch_id, *args, **kwargs):
        count = ReservationsBusinessLogicLayer().get_pending_reservation_count(
            user=request.user,
            tenant_id=tenant_id,
            branch_id=branch_id,
        )
        return Response(PendingCountResponseSerializer({"count": count}).data)


@extend_schema(
    tags=["Reservations"],
    summary="Free tables at a time",
    description=(
        "The floor plan tables guests may choose for this time and party, best first (the fewest "
        "empty chairs). Empty when the branch is not booked by table or the time is not free. Public."
    ),
    parameters=[AvailableTablesQuerySerializer],
    responses={200: AvailableTableSerializer(many=True)},
)
class AvailableTablesView(APIView):
    permission_classes = [permissions.AllowAny]

    def perform_authentication(self, request):
        return

    def get(self, request, *args, **kwargs):
        query = AvailableTablesQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        tables = ReservationsBusinessLogicLayer().get_available_tables(
            branch_id=data["branch_id"], day=data["date"], at=data["time"], party_size=data["guests"]
        )
        return Response(AvailableTableSerializer(tables, many=True).data)


@extend_schema(
    tags=["Reservations"],
    summary="Change my reservation",
    description=(
        "The customer changes their own open reservation (pending or confirmed, not started): its day, "
        "time, number of guests, table (null: any free table) or notes. A new time or party size needs a "
        "free time and a free table that suits it, like a new booking. The business is told."
    ),
    request=ChangeReservationRequestSerializer,
    responses={200: ReservationResponseSerializer},
)
class ReservationChangeView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, reservation_id, *args, **kwargs):
        serializer = ChangeReservationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reservation = ReservationsBusinessLogicLayer().change_reservation(
            customer=request.user, reservation_id=reservation_id, changes=dict(serializer.validated_data)
        )
        return Response(ReservationResponseSerializer(reservation).data)


@extend_schema(
    tags=["Reservations"],
    summary="Times my reservation could move to",
    description="Every time of the day with its status, for this many guests; the reservation does not block itself.",
    parameters=[ChangeSlotsQuerySerializer],
    responses={200: OpenApiTypes.OBJECT},
)
class ReservationChangeSlotsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, reservation_id, *args, **kwargs):
        query = ChangeSlotsQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        return Response(
            ReservationsBusinessLogicLayer().get_change_slots(
                customer=request.user, reservation_id=reservation_id, day=data["date"], party_size=data["guests"]
            )
        )


@extend_schema(
    tags=["Reservations"],
    summary="Tables my reservation could move to",
    description="Free tables at that day and time for this many guests, its own included, best first.",
    parameters=[ChangeTablesQuerySerializer],
    responses={200: AvailableTableSerializer(many=True)},
)
class ReservationChangeTablesView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, reservation_id, *args, **kwargs):
        query = ChangeTablesQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        tables = ReservationsBusinessLogicLayer().get_change_tables(
            customer=request.user, reservation_id=reservation_id, day=data["date"], at=data["time"],
            party_size=data["guests"],
        )
        return Response(AvailableTableSerializer(tables, many=True).data)


class ConsoleReservationTablesView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Reservations - Console"],
        summary="Tables for a reservation",
        description="Every table of the branch's floor plan: whether it suits the party, is free for this "
                    "reservation's time, and is held by it. Reservations view permission.",
        responses={200: ConsoleTableOptionSerializer(many=True)},
    )
    def get(self, request, tenant_id, reservation_id, *args, **kwargs):
        rows = ReservationsBusinessLogicLayer().get_table_options(
            user=request.user, tenant_id=tenant_id, reservation_id=reservation_id
        )
        return Response(ConsoleTableOptionSerializer(rows, many=True).data)

    @extend_schema(
        tags=["Reservations - Console"],
        summary="Seat a reservation at tables",
        description="One table, several put together, or none. Each must be free for its time; tables not "
                    "offered online may be used. reservations.manage at its branch.",
        request=SetReservationTablesRequestSerializer,
        responses={200: ConsoleReservationDetailSerializer},
    )
    def put(self, request, tenant_id, reservation_id, *args, **kwargs):
        serializer = SetReservationTablesRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reservation = ReservationsBusinessLogicLayer().set_tables(
            user=request.user, tenant_id=tenant_id, reservation_id=reservation_id,
            table_ids=serializer.validated_data["table_ids"],
        )
        return Response(ConsoleReservationDetailSerializer(reservation).data)


class ConsoleWalkInView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Reservations - Console"],
        summary="Seat walk-in guests",
        description="Guests without a reservation, seated now at free tables of the branch's floor plan. "
                    "They get the branch's usual time, or until the tables' next reservation (30 minutes at "
                    "least). reservations.manage at the branch.",
        request=WalkInRequestSerializer,
        responses={201: ConsoleReservationDetailSerializer},
    )
    def post(self, request, tenant_id, branch_id, *args, **kwargs):
        serializer = WalkInRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reservation = ReservationsBusinessLogicLayer().seat_walk_in(
            user=request.user, tenant_id=tenant_id, branch_id=branch_id, **serializer.validated_data,
        )
        return Response(ConsoleReservationDetailSerializer(reservation).data, status=201)
