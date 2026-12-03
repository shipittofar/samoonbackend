from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from menu.authorization.branch_menu import (
    RequireBranchMenuManagePermission,
    RequireBranchMenuViewPermission,
)
from menu.models import MenuTemplate
from menu.services.template_bll import apply, preview, templates_for_tenant
from tenants.models import Branch


@extend_schema(
    tags=["Menu - Templates"],
    summary="Ready-made menus for this branch's business type",
    description="Each menu comes as sections with items (text in ?language=), each marked already_added.",
)
class BranchMenuTemplateListView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuViewPermission]

    def get(self, request, branch_id):
        branch = get_object_or_404(Branch.objects.select_related("tenant"), pk=branch_id)
        language = request.query_params.get("language") or request.headers.get("Accept-Language", "")
        return Response([
            preview(template=template, branch=branch, language=language)
            for template in templates_for_tenant(branch.tenant)
        ])


class ApplyTemplateSerializer(serializers.Serializer):
    item_ids = serializers.ListField(child=serializers.UUIDField(), required=False, allow_empty=True)
    branch_ids = serializers.ListField(child=serializers.UUIDField(), required=False, allow_empty=True)
    prices = serializers.DictField(child=serializers.CharField(), required=False)
    language = serializers.CharField(required=False, allow_blank=True)


@extend_schema(
    tags=["Menu - Templates"],
    summary="Add a ready-made menu (or the chosen items of it) to the branch",
    description=(
        "item_ids picks items (default: all); prices sets the owner's price per item id; branch_ids "
        "adds to more branches at once. Items come with their categories, tags, option groups and "
        "pictures; what the branch already has is skipped."
    ),
    request=ApplyTemplateSerializer,
)
class BranchMenuTemplateApplyView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuManagePermission]

    def post(self, request, branch_id, template_id):
        template = get_object_or_404(MenuTemplate, pk=template_id)
        data = ApplyTemplateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        body = data.validated_data
        return Response(apply(
            template=template,
            user=request.user,
            branch_id=branch_id,
            item_ids=body.get("item_ids"),
            branch_ids=body.get("branch_ids"),
            prices=body.get("prices"),
            language=body.get("language") or request.headers.get("Accept-Language", ""),
        ))
