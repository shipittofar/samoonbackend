from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.views import APIView

from access.services.rbac_bll import rbac_bll
from bizcore.models import (
    ApprovalMode, ApprovalPolicy, ApprovalRequest, ApprovalStatus, BusinessAudit, BusinessModule, Module, ModuleStatus,
)
from bizcore.services import approvals, modules
from bizcore.services.authorization import allowed, is_owner, require_owner
from core.exceptions.tenant import TenantNotFoundException
from tenants.models import Tenant

PAGE = 50
ANY = {200: OpenApiTypes.OBJECT}


def member(user, tenant_id) -> None:
    """The person belongs to this business (or runs the platform)."""
    tenant = Tenant.objects.select_related("owner").filter(pk=tenant_id).first()
    if tenant is None:
        raise TenantNotFoundException()
    rbac_bll.assert_tenant_member(user=user, tenant=tenant)


def before(request) -> int | None:
    raw = request.query_params.get("before", "")
    if raw and not (raw.isascii() and raw.isdigit() and len(raw) < 19):
        raise serializers.ValidationError({"before": "Not a number."})
    return int(raw) if raw else None


class ModuleIn(serializers.Serializer):
    status = serializers.ChoiceField(ModuleStatus.choices)
    reason = serializers.CharField(max_length=500)
    version = serializers.IntegerField(min_value=0)
    idempotency_key = serializers.CharField(max_length=100)


class ModulesView(APIView):
    @extend_schema(tags=["Business modules"], summary="Which modules this business uses", responses=ANY)
    def get(self, request, tenant_id):
        member(request.user, tenant_id)
        rows = {m.module: m for m in BusinessModule.objects.filter(tenant_id=tenant_id)}
        return Response({"results": [
            {"module": m, "status": rows[m].status if m in rows else ModuleStatus.OFF,
             "version": rows[m].version if m in rows else 0} for m in Module.values]})


class ModuleView(APIView):
    @extend_schema(tags=["Business modules"], summary="Switch a module on, off or pause it", request=ModuleIn, responses=ANY)
    def post(self, request, tenant_id, module):
        member(request.user, tenant_id)
        if module not in Module.values:
            raise serializers.ValidationError({"module": "Unknown module."})
        data = ModuleIn(data=request.data)
        data.is_valid(raise_exception=True)
        d = data.validated_data
        row = modules.set_status(user=request.user, tenant_id=tenant_id, module=module, status=d["status"],
                                 reason=d["reason"], version=d["version"], key=d["idempotency_key"])
        return Response({"module": row.module, "status": row.status, "version": row.version})


class HistoryView(APIView):
    @extend_schema(tags=["Business modules"], summary="History of sensitive changes (owner)", responses=ANY)
    def get(self, request, tenant_id):
        member(request.user, tenant_id)
        require_owner(request.user, tenant_id)
        rows = BusinessAudit.objects.filter(tenant_id=tenant_id).order_by("-id")
        if (upto := before(request)) is not None:
            rows = rows.filter(pk__lt=upto)
        rows = list(rows[:PAGE + 1])
        return Response({
            "results": [{
                "id": r.pk, "action": r.action, "object_type": r.object_type, "object_id": r.object_id,
                "site_id": r.site_id, "actor_id": r.actor_id, "approved_by_id": r.approved_by_id,
                "reason": r.reason, "before": r.before, "after": r.after, "created_at": r.created_at,
            } for r in rows[:PAGE]],
            "next_before": rows[PAGE - 1].pk if len(rows) > PAGE else None,
        })


class PolicyRowIn(serializers.Serializer):
    min_value = serializers.DecimalField(max_digits=20, decimal_places=4, min_value=0)
    mode = serializers.ChoiceField(ApprovalMode.choices)
    required_count = serializers.IntegerField(min_value=1, max_value=5, default=1)


class PoliciesIn(serializers.Serializer):
    action = serializers.ChoiceField(sorted({
        "inventory.opening", "inventory.waste", "inventory.count_adjust", "inventory.cost_correction",
        "inventory.reversal"}))
    rows = PolicyRowIn(many=True, allow_empty=False)


def _policy(p) -> dict:
    return {"action": p.action, "site_id": p.site_id, "min_value": str(p.min_value), "mode": p.mode,
            "required_count": p.required_count}


class PoliciesView(APIView):
    @extend_schema(tags=["Approvals"], summary="The owner's approval limits", responses=ANY)
    def get(self, request, tenant_id):
        member(request.user, tenant_id)
        require_owner(request.user, tenant_id)
        modules.readable(tenant_id)
        rows = ApprovalPolicy.objects.filter(tenant_id=tenant_id).order_by("action", "min_value")
        return Response({"results": [_policy(p) for p in rows]})

    @extend_schema(tags=["Approvals"], summary="Replace the limits of one action", request=PoliciesIn, responses=ANY)
    def put(self, request, tenant_id):
        member(request.user, tenant_id)
        data = PoliciesIn(data=request.data)
        data.is_valid(raise_exception=True)
        made = approvals.set_policies(user=request.user, tenant_id=tenant_id, **data.validated_data)
        return Response({"results": [_policy(p) for p in made]})


def _request(row, user) -> dict:
    out = {
        "id": row.pk, "action": row.action, "site_id": row.site_id, "object_id": row.object_id, "reason": row.reason,
        "status": row.status, "required_count": row.required_count, "requested_by_id": row.requested_by_id,
        "created_at": row.created_at, "expires_at": row.expires_at,
        "decisions": [{"user_id": d.user_id, "approved": d.approved, "note": d.note, "own_request": d.own_request,
                       "created_at": d.created_at} for d in row.decisions.all()],
    }
    # Left out entirely, not blanked, for people who may not see values.
    if allowed(user, row.tenant_id, row.site_id, row.action, "inventory.view_cost"):
        out["value"] = None if row.value is None else str(row.value)
    return out


class RequestsView(APIView):
    @extend_schema(tags=["Approvals"], summary="Requests this person may decide, or made", responses=ANY)
    def get(self, request, tenant_id):
        member(request.user, tenant_id)
        user = request.user
        modules.readable(tenant_id)
        rows = ApprovalRequest.objects.filter(tenant_id=tenant_id).prefetch_related("decisions")
        wanted = request.query_params.get("status", ApprovalStatus.PENDING)
        if wanted not in ApprovalStatus.values:
            raise serializers.ValidationError({"status": "Unknown status."})
        rows = rows.filter(status=wanted)
        if not is_owner(user, tenant_id):
            sites = [s for s in rows.order_by().values_list("site_id", flat=True).distinct()
                     if allowed(user, tenant_id, s, "inventory.", approvals.DECIDE)]
            rows = rows.filter(site_id__in=sites) | rows.filter(requested_by=user)
        return Response({"results": [_request(r, user) for r in rows[:PAGE]]})


class DecideIn(serializers.Serializer):
    approve = serializers.BooleanField()
    note = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class DecideView(APIView):
    @extend_schema(tags=["Approvals"], summary="Approve or reject", request=DecideIn, responses=ANY)
    def post(self, request, tenant_id, request_id):
        member(request.user, tenant_id)
        data = DecideIn(data=request.data)
        data.is_valid(raise_exception=True)
        row = approvals.decide(user=request.user, tenant_id=tenant_id, request_id=request_id, **data.validated_data)
        return Response(_request(row, request.user))


class WithdrawView(APIView):
    @extend_schema(tags=["Approvals"], summary="Withdraw a request", request=None, responses=ANY)
    def post(self, request, tenant_id, request_id):
        member(request.user, tenant_id)
        row = approvals.withdraw(user=request.user, tenant_id=tenant_id, request_id=request_id)
        return Response(_request(row, request.user))
