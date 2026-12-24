from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from access.authorization import RequirePermission
from access.services import branch_permission_bll


class BranchPermissionSetSerializer(serializers.Serializer):
    permission = serializers.ChoiceField(choices=sorted(branch_permission_bll.BY_BRANCH))
    branch_id = serializers.UUIDField()
    allowed = serializers.BooleanField()


@extend_schema(tags=["Access - Permission Override"], summary="Permissions given to one person at one branch",
               request=BranchPermissionSetSerializer)
class MembershipBranchPermissionsView(APIView):
    """GET: every branch the person works at, with what is given there and
    whether the caller may decide. PUT: give or take away one permission at one
    branch; answers like GET."""

    def get_permissions(self):
        return [IsAuthenticated(), RequirePermission("staff.view" if self.request.method == "GET" else "staff.manage")()]

    def get(self, request, tenant_id, membership_id):
        return Response(branch_permission_bll.overview(
            tenant_id=tenant_id, membership_id=membership_id, viewer=request.user))

    def put(self, request, tenant_id, membership_id):
        body = BranchPermissionSetSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        change = branch_permission_bll.give if body.validated_data["allowed"] else branch_permission_bll.take
        change(tenant_id=tenant_id, membership_id=membership_id, branch_id=body.validated_data["branch_id"],
               slug=body.validated_data["permission"], actor_id=request.user.id)
        return self.get(request, tenant_id, membership_id)
