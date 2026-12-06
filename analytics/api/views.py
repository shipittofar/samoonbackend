"""Console analytics endpoints (mounted at /api/admin/analytics/).

Query: ``tenantId`` (required), ``branchId`` (optional, one branch), ``dateFrom``
and ``dateTo`` (ISO date or date-time; default the last 30 days).
"""
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from analytics import services

TAGS = ["Analytics"]
PARAMS = [
    OpenApiParameter("tenantId", str, required=True),
    OpenApiParameter("branchId", str, required=False),
    OpenApiParameter("dateFrom", str, required=False),
    OpenApiParameter("dateTo", str, required=False),
]


class _AnalyticsView(APIView):
    permission_classes = [IsAuthenticated]
    build = staticmethod(services.summary)

    def scope(self, request, branch_id=None):
        q = request.query_params
        return services.scope_for(
            user=request.user,
            tenant_id=q.get("tenantId"),
            branch_id=branch_id or q.get("branchId") or None,
            date_from=q.get("dateFrom"),
            date_to=q.get("dateTo"),
        )

    def get(self, request):
        return Response(type(self).build(self.scope(request)))


@extend_schema(tags=TAGS, summary="Headline numbers for a business or branch", parameters=PARAMS)
class SummaryView(_AnalyticsView):
    build = staticmethod(services.summary)


@extend_schema(tags=TAGS, summary="Revenue, orders, daily revenue and top items", parameters=PARAMS)
class RevenueView(_AnalyticsView):
    build = staticmethod(services.revenue)


@extend_schema(tags=TAGS, summary="Reservations: totals, upcoming, cancelled, occupancy", parameters=PARAMS)
class ReservationsView(_AnalyticsView):
    build = staticmethod(services.reservations)


@extend_schema(tags=TAGS, summary="Menu performance: top sellers, slow movers, categories", parameters=PARAMS)
class MenuView(_AnalyticsView):
    build = staticmethod(services.menu)


@extend_schema(tags=TAGS, summary="One branch: revenue, orders by status, reservations", parameters=PARAMS[:1] + PARAMS[2:])
class BranchView(_AnalyticsView):
    def get(self, request, branch_id):
        return Response(services.branch(self.scope(request, branch_id=branch_id)))
