"""Placeholder pictures per business type.

Everyone:    GET  /api/branches/type-pictures/                  {type: url}
Superusers:  GET  /api/superadmin/type-pictures/                every type, with its picture
             PUT  /api/superadmin/type-pictures/<type>/         {"image_asset_id": uuid}
             DELETE /api/superadmin/type-pictures/<type>/       back to the built-in drawing
"""
from __future__ import annotations

from django.core.cache import cache
from django.db import transaction
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from superadmin.api.permissions import IsPlatformSuperuser
from tenants.categories import catalog, is_known_type
from tenants.constants.business_type import BusinessType
from tenants.models import BusinessTypePicture

CACHE_KEY = "type-pictures:v1"
CACHE_SECONDS = 60 * 60


def picture_urls() -> dict[str, str]:
    """{business_type: public url} for the types that have a picture."""
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached
    urls = {
        p.business_type: p.image_asset.public_url()
        for p in BusinessTypePicture.objects.select_related("image_asset")
        if p.image_asset
    }
    urls = {k: v for k, v in urls.items() if v}
    cache.set(CACHE_KEY, urls, CACHE_SECONDS)
    return urls


def _rows() -> list[dict]:
    urls = picture_urls()
    labels = dict(BusinessType.choices)
    return [
        {"business_type": slug, "label": row["names"].get("en") or labels.get(slug, slug), "image_url": urls.get(slug)}
        for slug, row in catalog()["types"].items()
    ]


@extend_schema(tags=["Tenant - Branches"], summary="Placeholder picture of each business type")
class TypePicturesPublicView(APIView):
    permission_classes = (AllowAny,)
    authentication_classes: list = []

    def get(self, request):
        return Response(picture_urls())


class TypePictureInputSerializer(serializers.Serializer):
    image_asset_id = serializers.UUIDField()


@extend_schema(tags=["Superadmin - Catalog"], summary="Placeholder pictures per business type")
class TypePictureListView(APIView):
    permission_classes = [IsAuthenticated, IsPlatformSuperuser]

    def get(self, request):
        return Response(_rows())


@extend_schema(tags=["Superadmin - Catalog"], summary="Set or remove a business type's placeholder picture")
class TypePictureDetailView(APIView):
    permission_classes = [IsAuthenticated, IsPlatformSuperuser]

    def _check(self, business_type: str):
        if not is_known_type(business_type):
            return Response({"detail": "Unknown business type."}, status=status.HTTP_404_NOT_FOUND)
        return None

    @transaction.atomic
    def put(self, request, business_type: str):
        if (bad := self._check(business_type)) is not None:
            return bad
        body = TypePictureInputSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        from uploads.services.attach import _mark, detach_asset, get_ready_asset
        from uploads.state import UploadAssetStatus

        row, _ = BusinessTypePicture.objects.select_for_update().get_or_create(business_type=business_type)
        ready = get_ready_asset(
            asset_id=body.validated_data["image_asset_id"], user=request.user, purpose="catalog_image", instance=row
        )
        previous = row.image_asset
        if previous and previous.id != ready.id:
            detach_asset(previous)
        row.image_asset = ready
        row.save(update_fields=["image_asset", "updated_at"])
        _mark(ready, UploadAssetStatus.ATTACHED, attached_to_type=row._meta.label, attached_to_id=str(row.pk))
        cache.delete(CACHE_KEY)
        return Response(_rows())

    @transaction.atomic
    def delete(self, request, business_type: str):
        if (bad := self._check(business_type)) is not None:
            return bad
        from uploads.services.attach import detach_asset

        row = BusinessTypePicture.objects.filter(business_type=business_type).first()
        if row:
            asset = row.image_asset
            row.delete()
            if asset:
                detach_asset(asset)
        cache.delete(CACHE_KEY)
        return Response(_rows())
