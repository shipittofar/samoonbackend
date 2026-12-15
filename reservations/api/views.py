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
    AddWaitlistWalkInRequestSerializer,
    BookWaitlistRequestSerializer,
    CallWaitlistRequestSerializer,
    ConsoleWaitlistEntrySerializer,
    JoinWaitlistRequestSerializer,
    MyWaitlistEntrySerializer,
    SeatWaitlistRequestSerializer,
    WaitlistEntrySerializer,
    WaitlistQuerySerializer,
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
from reservations.services import ReservationsBusinessLogicLayer, rules, waitlist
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
            customer_id=data.get("customer"),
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


# ── Waitlist ─────────────────────────────────────────────────────────────────


class WaitlistJoinView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    throttle_scope = "reservation_create"

    def get_throttles(self):
        return [ScopedRateThrottle()] if self.request.method == "POST" else []

    @extend_schema(
        tags=["Reservations"], summary="My waitlist entries",
        description="The signed-in guest's entries still waiting (or called), with their place in line.",
        responses={200: MyWaitlistEntrySerializer(many=True)},
    )
    def get(self, request, *args, **kwargs):
        return Response(MyWaitlistEntrySerializer(waitlist.my_entries(request.user), many=True).data)

    @extend_schema(
        tags=["Reservations"], summary="Join a branch's waitlist",
        description="For a time of the branch's day that is full (`waitlist_time_open` when it can be booked). "
                    "When a table frees up then, the business may book it for the guest, who is told. "
                    "One entry per guest, branch and day.",
        request=JoinWaitlistRequestSerializer, responses={201: MyWaitlistEntrySerializer},
    )
    def post(self, request, *args, **kwargs):
        serializer = JoinWaitlistRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        entry = waitlist.join_online(
            customer=request.user, branch_id=data["branch_id"], day=data["date"], at=data["time"],
            party_size=data["party_size"], guest_name=data["guest_name"], guest_phone=data["guest_phone"],
            notes=data["notes"],
        )
        return Response(MyWaitlistEntrySerializer(entry).data, status=201)


class WaitlistLeaveView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Reservations"], summary="Leave a waitlist", request=None,
        responses={200: MyWaitlistEntrySerializer},
    )
    def post(self, request, entry_id, *args, **kwargs):
        entry = waitlist.leave(customer=request.user, entry_id=entry_id)
        return Response(WaitlistEntrySerializer(entry).data)


class ConsoleWaitlistView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Reservations - Console"], summary="A branch's waitlist",
        description="Who is waiting on the branch's local `date` (default today), in order: walk-ins and "
                    "online guests for a full time. `fits`: tables staff could give each now (walk-ins, and "
                    "online guests whose time has come) or at the time they wanted, best first. `done` counts "
                    "the day's entries by how they ended. reservations.view.",
        parameters=[WaitlistQuerySerializer], responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request, tenant_id, branch_id, *args, **kwargs):
        query = WaitlistQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = waitlist.branch_list(
            user=request.user, tenant_id=tenant_id, branch_id=branch_id, day=query.validated_data.get("date"),
        )
        return Response({**data, "entries": ConsoleWaitlistEntrySerializer(data["entries"], many=True).data})

    @extend_schema(
        tags=["Reservations - Console"], summary="Add walk-in guests to the waitlist",
        description="Guests at the door when no table is free; today. reservations.manage.",
        request=AddWaitlistWalkInRequestSerializer, responses={201: WaitlistEntrySerializer},
    )
    def post(self, request, tenant_id, branch_id, *args, **kwargs):
        serializer = AddWaitlistWalkInRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        entry = waitlist.add_walk_in(
            user=request.user, tenant_id=tenant_id, branch_id=branch_id, **serializer.validated_data,
        )
        return Response(WaitlistEntrySerializer(entry).data, status=201)


def _entry_args(request, tenant_id, entry_id) -> dict:
    return {"user": request.user, "tenant_id": tenant_id, "entry_id": entry_id}


class ConsoleWaitlistCallView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Reservations - Console"], summary="Call guests from the waitlist",
        description="Their table is ready now: guests with an account are told (with the table, when given). "
                    "Walk-ins, and online guests whose time has come. reservations.manage.",
        request=CallWaitlistRequestSerializer, responses={200: WaitlistEntrySerializer},
    )
    def post(self, request, tenant_id, entry_id, *args, **kwargs):
        body = CallWaitlistRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        entry = waitlist.call(**_entry_args(request, tenant_id, entry_id), table_id=body.validated_data.get("table_id"))
        return Response(WaitlistEntrySerializer(entry).data)


class ConsoleWaitlistSeatView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Reservations - Console"], summary="Seat guests from the waitlist",
        description="At free tables now, like walk-ins; the entry keeps the reservation made. reservations.manage.",
        request=SeatWaitlistRequestSerializer, responses={200: WaitlistEntrySerializer},
    )
    def post(self, request, tenant_id, entry_id, *args, **kwargs):
        body = SeatWaitlistRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        entry = waitlist.seat(**_entry_args(request, tenant_id, entry_id), table_ids=body.validated_data["table_ids"])
        return Response(WaitlistEntrySerializer(entry).data)


class ConsoleWaitlistBookView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Reservations - Console"], summary="Book a freed table for online guests",
        description="A table free at the time they wanted (still to come): a confirmed reservation is made "
                    "for them and they are told. reservations.manage.",
        request=BookWaitlistRequestSerializer, responses={200: WaitlistEntrySerializer},
    )
    def post(self, request, tenant_id, entry_id, *args, **kwargs):
        body = BookWaitlistRequestSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        entry = waitlist.book(**_entry_args(request, tenant_id, entry_id), table_id=body.validated_data["table_id"])
        return Response(WaitlistEntrySerializer(entry).data)


class ConsoleWaitlistRemoveView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Reservations - Console"], summary="Take guests off the waitlist",
        description="They left, or no longer wait. reservations.manage.",
        request=None, responses={200: WaitlistEntrySerializer},
    )
    def post(self, request, tenant_id, entry_id, *args, **kwargs):
        entry = waitlist.remove(**_entry_args(request, tenant_id, entry_id))
        return Response(WaitlistEntrySerializer(entry).data)
