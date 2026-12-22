"""Branch amenities.

Everyone:    GET    /api/branches/amenities/?business_types=cafe,gym   active ones, named in the request language
                                                                    (&include_inactive=1 adds disabled ones)
Superusers:  GET    /api/superadmin/amenities/                          all, with every language
             POST   /api/superadmin/amenities/                          {key, icon, business_types, names, is_active}
             PATCH  /api/superadmin/amenities/<id>/
             DELETE /api/superadmin/amenities/<id>/
             POST   /api/superadmin/amenities/reorder/                  {"ids": [...]} in the new order
             POST   /api/superadmin/amenities/translate/                {"ids": [...]?, "country"?} AI fills empty languages
"""
from __future__ import annotations

from django.db import transaction
from django.db.models import Max
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from superadmin.api.permissions import IsPlatformSuperuser
from tenants import amenities as service
from tenants.constants.business_type import BUSINESS_TYPE_VALUES
from tenants.models import Amenity


def serialize(amenity: Amenity) -> dict:
    return {
        "id": amenity.id,
        "key": amenity.key,
        "icon": amenity.icon,
        "business_types": list(amenity.business_types or []),
        "names": dict(amenity.names or {}),
        "missing": service.missing_languages(amenity.names),
        "is_active": amenity.is_active,
        "sort_order": amenity.sort_order,
    }


def _list() -> list[dict]:
    return [serialize(a) for a in Amenity.objects.order_by("sort_order", "key")]


@extend_schema(tags=["Tenant - Branches"], summary="Branch amenities for some business types")
class AmenitiesPublicView(APIView):
    permission_classes = (AllowAny,)
    authentication_classes: list = []

    def get(self, request):
        raw = request.query_params.getlist("business_types") or request.query_params.getlist("business_type")
        types = [t.strip() for value in raw for t in value.split(",") if t.strip()]
        include_inactive = request.query_params.get("include_inactive") in ("1", "true")
        return Response(service.catalog(types, include_inactive=include_inactive))


class AmenityInputSerializer(serializers.Serializer):
    key = serializers.SlugField(max_length=64)
    icon = serializers.CharField(max_length=64, required=False, allow_blank=True)
    business_types = serializers.ListField(child=serializers.CharField(), required=False)
    names = serializers.DictField(child=serializers.CharField(allow_blank=True), required=False)
    is_active = serializers.BooleanField(required=False)

    def validate_key(self, value):
        value = value.strip().lower()
        clash = Amenity.objects.filter(key=value)
        if self.instance is not None:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError("An amenity with this key already exists.")
        return value

    def validate_business_types(self, value):
        types = list(dict.fromkeys(t.strip() for t in value if t.strip()))
        bad = [t for t in types if t not in BUSINESS_TYPE_VALUES]
        if bad:
            raise serializers.ValidationError(f"Unknown business type(s): {', '.join(bad)}.")
        return types

    def validate_names(self, value):
        return service.clean_names(value)

    def validate(self, attrs):
        names = attrs.get("names", None if self.instance is not None else {})
        if names is not None and not names:
            raise serializers.ValidationError({"names": "Give the name in at least one language."})
        types = attrs.get("business_types", None if self.instance is not None else [])
        if types is not None and not types:
            raise serializers.ValidationError({"business_types": "Choose at least one business type."})
        return attrs


@extend_schema(tags=["Superadmin - Catalog"], summary="Branch amenities")
class AmenityListView(APIView):
    permission_classes = [IsAuthenticated, IsPlatformSuperuser]

    def get(self, request):
        return Response(_list())

    def post(self, request):
        body = AmenityInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        last = Amenity.objects.aggregate(m=Max("sort_order"))["m"]
        amenity = Amenity.objects.create(sort_order=0 if last is None else last + 1, **body.validated_data)
        service.clear_cache()
        return Response(serialize(amenity), status=status.HTTP_201_CREATED)


@extend_schema(tags=["Superadmin - Catalog"], summary="Edit or remove a branch amenity")
class AmenityDetailView(APIView):
    permission_classes = [IsAuthenticated, IsPlatformSuperuser]

    def _get(self, amenity_id):
        return Amenity.objects.filter(pk=amenity_id).first()

    def patch(self, request, amenity_id: int):
        amenity = self._get(amenity_id)
        if amenity is None:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        body = AmenityInputSerializer(amenity, data=request.data, partial=True)
        body.is_valid(raise_exception=True)
        for field, value in body.validated_data.items():
            setattr(amenity, field, value)
        amenity.save()
        service.clear_cache()
        return Response(serialize(amenity))

    def delete(self, request, amenity_id: int):
        amenity = self._get(amenity_id)
        if amenity is None:
            return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        amenity.delete()
        service.clear_cache()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Superadmin - Catalog"], summary="Put branch amenities in a new order")
class AmenityReorderView(APIView):
    permission_classes = [IsAuthenticated, IsPlatformSuperuser]

    @transaction.atomic
    def post(self, request):
        ids = request.data.get("ids") if isinstance(request.data, dict) else None
        if not isinstance(ids, list):
            return Response({"ids": "Send the ids in their new order."}, status=status.HTTP_400_BAD_REQUEST)
        by_id = {a.id: a for a in Amenity.objects.select_for_update()}
        order = []
        for value in ids:
            try:
                amenity = by_id.get(int(value))
            except (TypeError, ValueError):
                amenity = None
            if amenity is not None and amenity not in order:
                order.append(amenity)
        order += [a for a in sorted(by_id.values(), key=lambda a: (a.sort_order, a.key)) if a not in order]
        for n, amenity in enumerate(order):
            amenity.sort_order = n
        Amenity.objects.bulk_update(order, ["sort_order"])
        service.clear_cache()
        return Response(_list())


@extend_schema(tags=["Superadmin - Catalog"], summary="Fill empty amenity languages with AI")
class AmenityTranslateView(APIView):
    permission_classes = [IsAuthenticated, IsPlatformSuperuser]

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        queryset = Amenity.objects.order_by("sort_order", "key")
        ids = data.get("ids")
        if isinstance(ids, list) and ids:
            queryset = queryset.filter(pk__in=[i for i in ids if str(i).isdigit()])
        try:
            changed = service.translate_missing(list(queryset), country=str(data.get("country") or ""))
        except service.TranslationUnavailable as exc:
            return Response({"detail": exc.message, "code": exc.code}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"translated": len(changed), "results": _list()})
