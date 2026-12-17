"""Ready-made menu pictures.

Superusers:  /api/superadmin/menu-pictures/        list, create
             /api/superadmin/menu-pictures/<id>/   read, update, delete
Owners:      /api/menu/branches/<branch>/pictures/       suggestions for an item
             /api/menu/branches/<branch>/pictures/copy/  take a copy of one
"""
from __future__ import annotations

import uuid

from django.db import transaction
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from menu.api.catalog_serializers import MenuPictureSerializer
from menu.authorization.branch_menu import (
    RequireBranchMenuManagePermission,
    RequireBranchMenuViewPermission,
)
from menu.models import MenuCategory, MenuPicture
from menu.services import picture_library
from superadmin.api.permissions import IsPlatformSuperuser
from tenants.models import Branch

SUPERUSER = [IsAuthenticated, IsPlatformSuperuser]


@extend_schema(tags=["Superadmin - Catalog"], summary="Ready-made menu pictures (list / create)")
class MenuPictureListCreateView(generics.ListCreateAPIView):
    permission_classes = SUPERUSER
    serializer_class = MenuPictureSerializer
    pagination_class = None
    queryset = MenuPicture.objects.select_related("image_asset")

    @transaction.atomic
    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


@extend_schema(tags=["Superadmin - Catalog"], summary="Ready-made menu picture")
class MenuPictureDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = SUPERUSER
    serializer_class = MenuPictureSerializer
    queryset = MenuPicture.objects.select_related("image_asset")
    lookup_url_kwarg = "picture_id"

    @transaction.atomic
    def perform_update(self, serializer):
        serializer.save()

    @transaction.atomic
    def perform_destroy(self, instance):
        from uploads.services.attach import detach_asset

        asset = instance.image_asset
        instance.delete()
        detach_asset(asset)


class PictureCopySerializer(serializers.Serializer):
    asset = serializers.UUIDField()


@extend_schema(
    tags=["Menu - Catalog"],
    summary="Ready-made pictures suggested for a menu item",
    description=(
        "?name= is the item's name and ?category= its category id; the best matches come first, each with a "
        "reason (name | similar | category). ?search= looks through every picture instead (empty = all of them)."
    ),
)
class BranchPictureSuggestionsView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuViewPermission]

    def get(self, request, branch_id):
        branch = get_object_or_404(Branch.objects.select_related("tenant"), pk=branch_id)
        library = picture_library.library_for(branch)
        params = request.query_params
        if "search" in params:
            rows = library.search(params["search"])
        else:
            rows = library.suggest(params.get("name", ""), self._category_names(branch, params.get("category")))
        return Response({"results": picture_library.with_links(rows), "total": len(library.pictures)})

    @staticmethod
    def _category_names(branch, category_id) -> list[str]:
        try:
            category = MenuCategory.objects.filter(branch=branch, pk=uuid.UUID(str(category_id))).first()
        except ValueError:  # none chosen yet
            return []
        if category is None:
            return []
        translated = [(t or {}).get("name") for t in (category.translations or {}).values()]
        return [category.name, *[name for name in translated if name]]


@extend_schema(
    tags=["Menu - Catalog"],
    summary="Copy a ready-made picture for a menu item",
    description="Returns asset_id: the business's own copy, to be saved as the item's image_asset_id.",
    request=PictureCopySerializer,
)
class BranchPictureCopyView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuManagePermission]

    def post(self, request, branch_id):
        data = PictureCopySerializer(data=request.data)
        data.is_valid(raise_exception=True)
        branch = get_object_or_404(Branch.objects.select_related("tenant"), pk=branch_id)
        asset = picture_library.copy_for_item(branch=branch, asset_id=data.validated_data["asset"], user=request.user)
        return Response({"asset_id": str(asset.id)}, status=status.HTTP_201_CREATED)
