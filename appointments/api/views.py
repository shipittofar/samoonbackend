from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from appointments.api.serializers import (
    AppointmentSerializer,
    AppointmentStatusSerializer,
    AvailableTimesQuerySerializer,
    ConsoleListQuerySerializer,
    CreateAppointmentSerializer,
    ProviderSerializer,
    ProviderWriteSerializer,
    PublicProviderSerializer,
    RescheduleAppointmentSerializer,
    SettingsSerializer,
    service_out,
)
from appointments.services.bll import AppointmentsService
from appointments.services.slots import settings_for

service = AppointmentsService()


class _Public(APIView):
    permission_classes = [permissions.AllowAny]

    def perform_authentication(self, request):
        # Public, and never looks at the user: an expired token must not turn it into a 401.
        return


@extend_schema(tags=["Appointments"], summary="What can be booked at a branch", responses={200: OpenApiTypes.OBJECT})
class CatalogView(_Public):
    def get(self, request, branch_id):
        data = service.catalog(branch_id=branch_id)
        return Response({
            "enabled": data["enabled"],
            "auto_confirm": data["auto_confirm"],
            "services": [service_out(s, data["currency"]) for s in data["services"]],
            "providers": PublicProviderSerializer(data["providers"], many=True).data,
        })


@extend_schema(
    tags=["Appointments"], summary="Free times",
    description='Free local times ("10:30") for a service on one day, and who is free then.',
    parameters=[AvailableTimesQuerySerializer], responses={200: OpenApiTypes.OBJECT},
)
class AvailableTimesView(_Public):
    def get(self, request):
        q = AvailableTimesQuerySerializer(data=request.query_params)
        q.is_valid(raise_exception=True)
        d = q.validated_data
        return Response(service.available_times(
            branch_id=d["branch_id"], service_id=d["service_id"], day=d["date"], provider_id=d.get("provider_id"),
            exclude_id=d.get("exclude_id"),
        ))


class _Page(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


class MyAppointmentsView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    throttle_scope = "reservation_create"

    def get_throttles(self):
        return [ScopedRateThrottle()] if self.request.method == "POST" else []

    @extend_schema(tags=["Appointments"], summary="My appointments", responses={200: AppointmentSerializer(many=True)})
    def get(self, request):
        pager = _Page()
        rows = pager.paginate_queryset(service.list_for_customer(customer=request.user), request, view=self)
        return pager.get_paginated_response(AppointmentSerializer(rows, many=True).data)

    @extend_schema(tags=["Appointments"], summary="Book an appointment", request=CreateAppointmentSerializer,
                   responses={201: AppointmentSerializer})
    def post(self, request):
        s = CreateAppointmentSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = service.create(customer=request.user, data=dict(s.validated_data))
        return Response(AppointmentSerializer(row).data, status=201)


@extend_schema(tags=["Appointments"], summary="Cancel my appointment", responses={200: AppointmentSerializer})
class CancelView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, appointment_id):
        return Response(AppointmentSerializer(service.cancel(customer=request.user, appointment_id=appointment_id)).data)


@extend_schema(tags=["Appointments"], summary="Move my appointment", request=RescheduleAppointmentSerializer,
               responses={200: AppointmentSerializer})
class RescheduleView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, appointment_id):
        s = RescheduleAppointmentSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = service.reschedule(
            customer=request.user, appointment_id=appointment_id,
            at=s.validated_data["time"], day=s.validated_data.get("date"),
        )
        return Response(AppointmentSerializer(row).data)


# ── Console ──────────────────────────────────────────────────────────────────


class ConsoleListView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=["Appointments - Console"], summary="Appointments", parameters=[ConsoleListQuerySerializer],
                   responses={200: OpenApiTypes.OBJECT})
    def get(self, request, tenant_id):
        q = ConsoleListQuerySerializer(data=request.query_params)
        q.is_valid(raise_exception=True)
        d = q.validated_data
        qs, counts, scope = service.console_list(
            user=request.user, tenant_id=tenant_id, branch_id=d.get("branch_id"), day=d.get("date"),
            provider_id=d.get("provider_id"), status=d.get("status", ""), mine=d.get("mine", False),
        )
        pager = _Page()
        pager.page_size = 200
        rows = pager.paginate_queryset(qs, request, view=self)
        response = pager.get_paginated_response(AppointmentSerializer(rows, many=True).data)
        response.data["counts"] = counts
        # my_provider_ids: providers linked to my account; own_only: I see only theirs.
        response.data.update(scope)
        return response


@extend_schema(tags=["Appointments - Console"], summary="One appointment", responses={200: AppointmentSerializer})
class ConsoleDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id, appointment_id):
        return Response(AppointmentSerializer(
            service.console_get(user=request.user, tenant_id=tenant_id, appointment_id=appointment_id)
        ).data)


@extend_schema(tags=["Appointments - Console"], summary="Change an appointment's status",
               request=AppointmentStatusSerializer, responses={200: AppointmentSerializer})
class StatusView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, appointment_id):
        s = AppointmentStatusSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = service.set_status(user=request.user, appointment_id=appointment_id, status=s.validated_data["status"])
        return Response(AppointmentSerializer(row).data)


class ProvidersView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=["Appointments - Console"], summary="Providers of a branch", responses={200: ProviderSerializer(many=True)})
    def get(self, request, tenant_id, branch_id):
        branch = service.setup_branch(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=False)
        return Response(ProviderSerializer(service.providers(branch), many=True).data)

    @extend_schema(tags=["Appointments - Console"], summary="Add a provider", request=ProviderWriteSerializer,
                   responses={201: ProviderSerializer})
    def post(self, request, tenant_id, branch_id):
        branch = service.setup_branch(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=True)
        s = ProviderWriteSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(ProviderSerializer(service.save_provider(branch, dict(s.validated_data))).data, status=201)


class ProviderDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=["Appointments - Console"], summary="Change a provider", request=ProviderWriteSerializer,
                   responses={200: ProviderSerializer})
    def patch(self, request, tenant_id, branch_id, provider_id):
        branch = service.setup_branch(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=True)
        provider = service.get_provider(branch, provider_id)
        s = ProviderWriteSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        return Response(ProviderSerializer(service.save_provider(branch, dict(s.validated_data), provider)).data)

    @extend_schema(tags=["Appointments - Console"], summary="Remove a provider (switched off if it has appointments)",
                   responses={200: OpenApiTypes.OBJECT})
    def delete(self, request, tenant_id, branch_id, provider_id):
        branch = service.setup_branch(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=True)
        kept = service.remove_provider(branch, provider_id)
        return Response({"deleted": kept is None, "provider": ProviderSerializer(kept).data if kept else None})


class SettingsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=["Appointments - Console"], summary="Booking switches of a branch", responses={200: SettingsSerializer})
    def get(self, request, tenant_id, branch_id):
        branch = service.setup_branch(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=False)
        return Response(SettingsSerializer(settings_for(branch)).data)

    @extend_schema(tags=["Appointments - Console"], summary="Save booking switches", request=SettingsSerializer,
                   responses={200: SettingsSerializer})
    def put(self, request, tenant_id, branch_id):
        branch = service.setup_branch(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=True)
        s = SettingsSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        return Response(SettingsSerializer(service.save_settings(branch, dict(s.validated_data))).data)
