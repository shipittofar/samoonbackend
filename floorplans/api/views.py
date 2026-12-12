from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from core.exceptions import BranchNotFoundException, ReservationsDisabledException
from superadmin.api.permissions import IsPlatformSuperuser
from floorplans.api.serializers import CopyIn, LayoutIn, PublicQuery, StatsQuery, TimelineQuery
from floorplans.models import FixtureKind, FloorPlan, TableKind, TableShape, TableTag
from floorplans.services import access, defaults
from floorplans.services.layout import (
    LIMITS, copy_layout, plan_of, public_backgrounds, save_layout, serialize, summary, tables_for_party,
)
from floorplans.services.live import live_floor
from floorplans.services.stats import DEFAULT_DAYS, default_range, table_stats
from floorplans.services.timeline import table_timeline
from floorplans.services.tables import public_table, regenerate_table_qr, table_qr_codes
from reservations.selectors import ReservationsDataAccessLayer
from reservations.services.slots import branch_zone

CHOICES = {
    "table_kinds": TableKind.values,
    "table_shapes": TableShape.values,
    "table_tags": TableTag.values,
    "fixture_kinds": FixtureKind.values,
}


def _console_out(plan, *, editable: bool) -> dict:
    return {**serialize(plan), "can_edit": editable, "limits": LIMITS, "choices": CHOICES}


class PlatformDefaultsView(APIView):
    """Floor plan defaults for every business: palette fixtures and the QR card template."""

    permission_classes = [IsPlatformSuperuser]

    @extend_schema(tags=["Floor plans - Platform"], summary="Floor plan defaults", responses={200: OpenApiTypes.OBJECT})
    def get(self, request):
        return Response(defaults.admin_view())

    @extend_schema(
        tags=["Floor plans - Platform"], summary="Save floor plan defaults",
        description="`fixture_kinds`: what the editor's palette offers (at least one). "
                    "`print`: `size` (small, medium, large), `show_branch`, `show_details`, "
                    "`hint` per language (fa, en, ar; empty = built-in wording).",
        request=OpenApiTypes.OBJECT, responses={200: OpenApiTypes.OBJECT},
    )
    def put(self, request):
        return Response(defaults.save(request.data, actor=request.user))


class ConsoleDefaultsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Floor plans - Console"], summary="Floor plan defaults that apply",
        description="The palette's fixture kinds and the QR card template, as the platform set them.",
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request):
        return Response(defaults.current())


class ConsoleBranchesView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Floor plans - Console"], summary="Floor plans of the business's branches",
        description="One row per branch the caller may view: whether it has a layout and its size, "
                    "e.g. to choose where to copy a layout.",
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request, tenant_id):
        rows = []
        for branch in access.viewable_branches(user=request.user, tenant_id=tenant_id):
            rows.append({
                "branch_id": branch.id,
                "branch_name": branch.name,
                "can_edit": access.can_edit(user=request.user, tenant_id=tenant_id, branch_id=branch.id),
                **summary(FloorPlan.objects.filter(branch=branch).first()),
            })
        return Response(rows)


class ConsoleLayoutView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=["Floor plans - Console"], summary="A branch's floor plan", responses={200: OpenApiTypes.OBJECT})
    def get(self, request, tenant_id, branch_id):
        branch = access.branch_for(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=False)
        editable = access.can_edit(user=request.user, tenant_id=tenant_id, branch_id=branch.id)
        return Response(_console_out(plan_of(branch), editable=editable))

    @extend_schema(
        tags=["Floor plans - Console"], summary="Save a branch's floor plan",
        description="The whole layout. Rows keep their ids; rows left out are removed. "
                    "`version` must be the one the edit started from (409 when someone saved meanwhile).",
        request=LayoutIn, responses={200: OpenApiTypes.OBJECT},
    )
    def put(self, request, tenant_id, branch_id):
        branch = access.branch_for(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=True)
        body = LayoutIn(data=request.data)
        body.is_valid(raise_exception=True)
        plan = save_layout(branch, body.validated_data["floors"], version=body.validated_data["version"], actor=request.user)
        return Response(_console_out(plan, editable=True))


class ConsoleCopyView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Floor plans - Console"], summary="Copy a branch's floor plan to other branches",
        description="All or none. A branch that already has a layout is replaced only with `replace: true` "
                    "(else 409 floor_plan_exists, listing them).",
        request=CopyIn, responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request, tenant_id, branch_id):
        source = access.branch_for(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=False)
        body = CopyIn(data=request.data)
        body.is_valid(raise_exception=True)
        targets = [
            access.branch_for(user=request.user, tenant_id=tenant_id, branch_id=target_id, edit=True)
            for target_id in dict.fromkeys(body.validated_data["branch_ids"])
            if target_id != source.id
        ]
        plans = copy_layout(source=source, targets=targets, replace=body.validated_data["replace"], actor=request.user)
        return Response({"copied": [{"branch_id": p.branch_id, **summary(p)} for p in plans]})


class PublicLayoutView(APIView):
    permission_classes = [permissions.AllowAny]

    def perform_authentication(self, request):
        # Public, and never looks at the user: an expired token must not turn it into a 401.
        return

    @extend_schema(
        tags=["Floor plans"], summary="A branch's floor plan for guests",
        description="With ?guests=, each table says whether it suits that many guests, and "
                    "`suggested_table_ids` lists the suitable bookable ones, best first.",
        parameters=[PublicQuery], responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request, branch_id):
        query = PublicQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        branch = ReservationsDataAccessLayer.get_active_branch(branch_id)
        if branch is None:
            raise BranchNotFoundException()
        if not branch.reservations_enabled:
            raise ReservationsDisabledException()
        plan = plan_of(branch)
        out = public_backgrounds(serialize(plan))
        out.pop("copied_from")
        guests = query.validated_data.get("guests")
        if guests is not None:
            suggested = [t.id for t in tables_for_party(plan, guests)]
            fitting = set(suggested)
            for floor in out["floors"]:
                for table in floor["tables"]:
                    table["fits"] = table["id"] in fitting
            out["suggested_table_ids"] = suggested
        return Response(out)


class ConsoleLiveView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Floor plans - Console"], summary="What is happening at the branch's tables now",
        description="Each table's live state (free, reserved, due, seated), the reservation "
                    "behind it, the next one and its open dine-in orders; `unplaced` lists "
                    "reservations due soon or seated without a table. Draw it over the layout.",
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request, tenant_id, branch_id):
        branch = access.branch_for(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=False)
        return Response(live_floor(branch))


class ConsoleTimelineView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Floor plans - Console"], summary="The branch's day, table by table",
        description="Every reservation of the branch's local `date` (default today) by the tables it "
                    "holds, for a timeline: `start`..`end` spans the opening hours and every reservation "
                    "of the day (whole hours); `closed` when the day has no opening hours. Reservations "
                    "without a table are in `unplaced`.",
        parameters=[TimelineQuery], responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request, tenant_id, branch_id):
        branch = access.branch_for(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=False)
        query = TimelineQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        day = query.validated_data.get("date") or timezone.now().astimezone(branch_zone(branch)).date()
        return Response(table_timeline(branch, day))


class ConsoleStatsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Floor plans - Console"], summary="How the branch's tables were used",
        description="Per table over the branch's local days date_from..date_to, or the last `days` "
                    "(default 30, at most 92): visits (guests who came, walk-ins too), guests, no-shows, time taken within "
                    "opening hours (occupancy 0..1), turns per open day and seat fill; totals and arrivals "
                    "by hour of the day.",
        parameters=[StatsQuery], responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request, tenant_id, branch_id):
        branch = access.branch_for(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=False)
        query = StatsQuery(data=request.query_params)
        query.is_valid(raise_exception=True)
        first = query.validated_data.get("date_from")
        last = query.validated_data.get("date_to")
        if first is None:
            first, last = default_range(branch, query.validated_data.get("days") or DEFAULT_DAYS)
        return Response(table_stats(branch, first, last))


class ConsoleTableQrCodesView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Floor plans - Console"], summary="QR codes of a branch's tables",
        description="Every table of the saved layout with its printed QR code (one is made for a table "
                    "that has none yet). The code opens the table's page for guests.",
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request, tenant_id, branch_id):
        branch = access.branch_for(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=False)
        return Response(table_qr_codes(branch, request))


class ConsoleTableQrRegenerateView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(
        tags=["Floor plans - Console"], summary="Give a table a new QR code",
        description="The old printed code stops working (e.g. a copied sticker). 400 table_not_found "
                    "for a table that is not on the saved layout.",
        request=None, responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request, tenant_id, branch_id, table_id):
        branch = access.branch_for(user=request.user, tenant_id=tenant_id, branch_id=branch_id, edit=True)
        return Response(regenerate_table_qr(branch, table_id, request))


class PublicTableView(APIView):
    permission_classes = [permissions.AllowAny]

    def perform_authentication(self, request):
        return

    @extend_schema(
        tags=["Floor plans"], summary="A table a guest scanned",
        description="The table (code, seats, floor, area) and its branch, so the guest can order to it. "
                    "400 table_not_found when it was removed from the plan.",
        responses={200: OpenApiTypes.OBJECT},
    )
    def get(self, request, table_id):
        return Response(public_table(table_id))
