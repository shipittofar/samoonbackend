"""/api/geo/ — public lists the location pickers read (names in the request's language).

GET provinces/?country=IR                      provinces of a country
GET cities/?country=IR&province=IR.26&q=…      cities, largest first (limit ≤ 500)
GET cities/?ids=1,2                            given cities (saved values)
"""
from __future__ import annotations

from django.urls import path
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from geo.models import City, Province
from geo.services import request_language, search_cities, serialize_city, serialize_province

MAX_LIMIT = 500


class _Public(APIView):
    permission_classes = (AllowAny,)
    authentication_classes = ()

    def cached(self, data) -> Response:
        response = Response(data)
        response["Cache-Control"] = "public, max-age=86400"
        response["Vary"] = "Accept-Language"
        return response


class ProvinceListAPIView(_Public):
    def get(self, request):
        language = request_language(request)
        country = (request.query_params.get("country") or "").upper()[:2]
        qs = Province.objects.filter(country_code=country) if country else Province.objects.none()
        rows = sorted((serialize_province(p, language) for p in qs), key=lambda r: r["name"])
        return self.cached({"results": rows})


class CityListAPIView(_Public):
    def get(self, request):
        language = request_language(request)
        params = request.query_params
        ids = [int(x) for x in (params.get("ids") or "").split(",") if x.strip().isdigit()][:200]
        if ids:
            cities = list(City.objects.select_related("province").filter(id__in=ids))
        else:
            country = (params.get("country") or "").upper()[:2]
            if not country:
                return self.cached({"results": []})
            try:
                limit = max(1, min(int(params.get("limit") or 50), MAX_LIMIT))
            except ValueError:
                limit = 50
            cities = search_cities(
                country_code=country, province_code=params.get("province") or "",
                query=params.get("q") or "", limit=limit,
            )
        return self.cached({"results": [serialize_city(c, language) for c in cities]})


urlpatterns = [
    path("provinces/", ProvinceListAPIView.as_view(), name="provinces"),
    path("cities/", CityListAPIView.as_view(), name="cities"),
]
