from dataclasses import replace

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.generics import ListAPIView

from tenants.api.serializers.response.discover_response import (
    DiscoverTenantResponseSerializer,
)
from tenants.api.views.tenant import DefaultPagination
from tenants.services import TenantBusinessLogicLayer


tenant_bll = TenantBusinessLogicLayer()

_TRUE_VALUES = {"1", "true", "yes", "on"}


def only_reservation_branches(tenants) -> list:
    """Tenants with at least one branch whose own reservation switch is on,
    each carrying only those branches. Copies: rows may come from the cache."""
    out = []
    for tenant in tenants:
        branches = [
            b for b in (tenant.branches or [])
            if getattr(b, "reservations_enabled", False)
        ]
        if branches:
            out.append(replace(tenant, branches=branches))
    return out


@extend_schema(
    tags=["Public - Discover"],
    summary="list marketplace tenants with public branches",
    parameters=[
        OpenApiParameter(
            "reservations",
            OpenApiTypes.BOOL,
            description=(
                "true: only businesses with a branch that takes reservations, "
                "listing only those branches (Branch.reservations_enabled)."
            ),
        ),
    ],
)
class DiscoverListAPIView(ListAPIView):
    """GET /api/public/discover/ — paginated public marketplace directory.

    Returns active tenants, their public marketplace metadata, and
    marketplace-visible branches in a single response.
    """

    serializer_class = DiscoverTenantResponseSerializer
    pagination_class = DefaultPagination
    permission_classes = ()
    authentication_classes = ()

    def get_queryset(self):
        tenants = tenant_bll.get_discover_tenants()
        flag = (self.request.query_params.get("reservations") or "").strip().lower()
        if flag in _TRUE_VALUES:
            return only_reservation_branches(tenants)
        return tenants
