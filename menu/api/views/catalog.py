"""Platform catalog.

Superusers:  /api/superadmin/catalog/<kind>/            list, create
             /api/superadmin/catalog/<kind>/<id>/       read, update, delete
Owners:      /api/menu/branches/<branch>/catalog/<kind>/  suggestions for this branch
             /api/menu/branches/<branch>/catalog/import/  copy the chosen entries
<kind> is categories | items | tags | extra-groups.
"""
from __future__ import annotations

from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from menu.api.catalog_serializers import SERIALIZERS, CatalogImportSerializer
from menu.authorization.branch_menu import (
    RequireBranchMenuManagePermission,
    RequireBranchMenuViewPermission,
)
from menu.services import catalog_bll
from superadmin.api.permissions import IsPlatformSuperuser
from tenants.models import Branch

SUPERUSER = [IsAuthenticated, IsPlatformSuperuser]


class _KindMixin:
    def get_serializer_class(self):
        return SERIALIZERS[self._kind()]

    def _kind(self) -> str:
        kind = self.kwargs["kind"]
        catalog_bll.catalog_model(kind)  # 400 for an unknown kind
        return kind

    def get_queryset(self):
        model = catalog_bll.catalog_model(self._kind())
        qs = model.objects.all()
        if self._kind() == "items":
            qs = qs.select_related("category").prefetch_related("tags", "extra_groups")
            category = self.request.query_params.get("category")
            if category:
                qs = qs.filter(category_id=category)
        business_type = self.request.query_params.get("business_type")
        if business_type:
            return [e for e in qs if not e.business_types or business_type in e.business_types]
        return qs


@extend_schema(tags=["Superadmin - Catalog"], summary="Platform catalog entries (list / create)")
class CatalogListCreateView(_KindMixin, generics.ListCreateAPIView):
    permission_classes = SUPERUSER
    pagination_class = None

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


@extend_schema(tags=["Superadmin - Catalog"], summary="Platform catalog entry")
class CatalogDetailView(_KindMixin, generics.RetrieveUpdateDestroyAPIView):
    permission_classes = SUPERUSER
    lookup_url_kwarg = "entry_id"

    def get_object(self):
        model = catalog_bll.catalog_model(self._kind())
        return get_object_or_404(model, pk=self.kwargs["entry_id"])

    def destroy(self, request, *args, **kwargs):
        try:
            return super().destroy(request, *args, **kwargs)
        except ProtectedError:
            raise ValidationError({"detail": "Move or delete the items in this category first."})


@extend_schema(
    tags=["Menu - Catalog"],
    summary="Ready-made entries this branch can add",
    description="?search= filters by name; ?language=fa|en|ar picks the text. Each row says already_added.",
)
class BranchCatalogSuggestionsView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuViewPermission]

    def get(self, request, branch_id, kind):
        branch = get_object_or_404(Branch.objects.select_related("tenant"), pk=branch_id)
        language = request.query_params.get("language") or request.headers.get("Accept-Language", "")
        return Response(
            catalog_bll.suggestions(
                kind=kind, branch=branch, language=language, search=request.query_params.get("search", "")
            )
        )


@extend_schema(
    tags=["Menu - Catalog"],
    summary="Add chosen ready-made entries to the branch",
    description=(
        "Copies the chosen entries (an item brings its category, tags and option groups). "
        "Entries the branch already has are skipped. branch_ids adds them to more branches "
        "at once; prices sets the owner's price per item id (default: the suggested price)."
    ),
    request=CatalogImportSerializer,
)
class BranchCatalogImportView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuManagePermission]

    def post(self, request, branch_id):
        data = CatalogImportSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        body = data.validated_data
        result = catalog_bll.import_selection(
            user=request.user,
            branch_id=branch_id,
            kind=body["kind"],
            ids=body["ids"],
            branch_ids=body.get("branch_ids"),
            prices=body.get("prices"),
            language=body.get("language") or request.headers.get("Accept-Language", ""),
        )
        return Response(result, status=status.HTTP_200_OK)
