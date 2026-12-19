from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from tenants.city_boundaries import CityBoundaryError, search_city_boundaries


@extend_schema(
    tags=["Tenant - Branches"],
    summary="Find a city or region border for a branch service area",
    parameters=[
        OpenApiParameter("q", str, description="City or region name"),
        OpenApiParameter("lang", str, description="Language of the names, e.g. fa"),
    ],
)
class CityBoundarySearchAPIView(APIView):
    """Console helper: places named like ``q``, each with a simplified border."""

    permission_classes = (IsAuthenticated,)
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "city_boundary_search"

    def get(self, request, *args, **kwargs):
        query = request.query_params.get("q", "")
        language = request.query_params.get("lang") or request.headers.get("Accept-Language", "fa")
        try:
            results = search_city_boundaries(query, language)
        except CityBoundaryError:
            return Response(
                {"detail": "The map server could not be reached. Try again, or draw the area on the map."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"results": results})
