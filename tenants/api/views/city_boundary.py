from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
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
        OpenApiParameter("country", str, description="ISO country code to search in, e.g. IR"),
    ],
)
class CityBoundarySearchAPIView(APIView):
    """Console helper: places named like ``q``, each with a simplified border."""

    # Open: the business sign-up form picks its city here too. Throttled per
    # user, or per address for visitors; results are cached for a month.
    permission_classes = (AllowAny,)
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "city_boundary_search"

    def get(self, request, *args, **kwargs):
        query = request.query_params.get("q", "")
        language = request.query_params.get("lang") or request.headers.get("Accept-Language", "fa")
        country = request.query_params.get("country", "")
        try:
            results = search_city_boundaries(query, language, country)
        except CityBoundaryError:
            return Response(
                {"detail": "The map server could not be reached. Try again, or draw the area on the map."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response({"results": results})


MAX_AREA_IDS = 200


@extend_schema(
    tags=["Public"],
    summary="City borders by id (a branch's default service area)",
    parameters=[OpenApiParameter("ids", str, description="Comma-separated CityArea ids (cityAreaId on branches)")],
)
class CityAreaListAPIView(APIView):
    """Borders of the cities branches are in. Only ready borders are returned."""

    permission_classes = (AllowAny,)
    authentication_classes = ()

    def get(self, request, *args, **kwargs):
        from tenants.models import CityArea, CityAreaStatus

        ids: list[int] = []
        for raw in (request.query_params.get("ids") or "").split(","):
            raw = raw.strip()
            if raw.isdigit():
                ids.append(int(raw))
        ids = list(dict.fromkeys(ids))[:MAX_AREA_IDS]
        rows = CityArea.objects.filter(id__in=ids, status=CityAreaStatus.READY).values("id", "name", "points") if ids else []
        response = Response({"results": [{"id": r["id"], "name": r["name"], "points": r["points"]} for r in rows]})
        # Borders hardly change; a day of browser/proxy caching is safe.
        response["Cache-Control"] = "public, max-age=86400"
        return response
