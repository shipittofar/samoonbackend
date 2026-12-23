"""Reading only. Recording goods comes with section 1.3 of the design."""
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from bizcore.api.views import PAGE, before, member
from bizcore.models import Module
from bizcore.services import modules
from inventory.models import StockMove
from inventory.services.access import VIEW, VIEW_COST, authorize_site, may, visible_sites

ANY = {200: OpenApiTypes.OBJECT}


class SitesView(APIView):
    @extend_schema(tags=["Inventory"], summary="Stock sites this person reaches", responses=ANY)
    def get(self, request, tenant_id):
        member(request.user, tenant_id)
        modules.require(tenant_id, Module.INVENTORY)
        return Response({"results": [
            {"id": s.pk, "name": s.name, "kind": s.kind, "branch_id": s.branch_id, "is_active": s.is_active}
            for s in visible_sites(request.user, tenant_id)]})


class MovesView(APIView):
    @extend_schema(tags=["Inventory"], summary="Stock moves of a site, newest first", responses=ANY)
    def get(self, request, tenant_id, site_id):
        member(request.user, tenant_id)
        site = authorize_site(request.user, tenant_id, site_id, VIEW)
        costs = may(request.user, tenant_id, site_id, VIEW_COST)
        rows = StockMove.objects.filter(site=site).select_related("document", "item", "location", "lot").order_by("-id")
        if (upto := before(request)) is not None:
            rows = rows.filter(pk__lt=upto)
        rows = list(rows[:PAGE + 1])
        return Response({"results": [_move(m, costs) for m in rows[:PAGE]],
                         "next_before": rows[PAGE - 1].pk if len(rows) > PAGE else None})


def _move(m, costs: bool) -> dict:
    out = {
        "id": m.pk, "document_id": m.document_id, "document_type": m.document.type, "number": m.document.number,
        "kind": m.kind, "item": {"id": m.item_id, "name": m.item.name, "unit": m.item.base_unit},
        "location": {"id": m.location_id, "name": m.location.name},
        "lot": {"id": m.lot_id, "lot_no": m.lot.lot_no, "expires_at": m.lot.expires_at} if m.lot_id else None,
        "qty": str(m.qty), "occurred_at": m.occurred_at, "posted_at": m.posted_at,
    }
    if costs:  # otherwise the answer does not even say that a value exists
        out |= {"value": str(m.value), "cost_state": m.cost_state}
    return out
