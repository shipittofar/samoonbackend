import uuid
from datetime import timedelta

from django.utils import timezone
from django.utils.dateparse import parse_datetime
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from loyalty import services
from loyalty.api.serializers import (
    AccountSerializer,
    AdjustSerializer,
    CodeLookupSerializer,
    MemberSerializer,
    ProgramSerializer,
    RedemptionSerializer,
    RewardSerializer,
    TransactionSerializer,
    UseCodeSerializer,
)

TAG = ["Loyalty"]
CONSOLE = ["Loyalty - Console"]


class _Page(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100


def _summary_out(data: dict) -> dict:
    program = data["program"]
    account = data["account"]
    return {
        "tenant_id": str(data["tenant"].id),
        "business_name": data["tenant"].name,
        "enabled": bool(program.pk and program.enabled),
        "rates": program.rates(),
        "expiry_months": program.expiry_months,
        "account": AccountSerializer(account).data if account else None,
        "points": account.points if account else 0,
        "lifetime_points": account.lifetime_points if account else 0,
        **data["progress"],
        "rewards": RewardSerializer(data["rewards"], many=True).data,
        "codes": RedemptionSerializer(data["codes"], many=True).data,
    }


@extend_schema(tags=TAG, summary="A business's club as I see it (guests: the rules and rewards, no points)",
               responses={200: OpenApiTypes.OBJECT})
class SummaryView(APIView):
    # Guests may look, so the business page can invite them to join.
    permission_classes = [permissions.AllowAny]

    def get(self, request, tenant_id):
        return Response(_summary_out(services.summary(tenant_id=tenant_id, user=request.user)))


@extend_schema(tags=TAG, summary="My point history at a business", responses={200: TransactionSerializer(many=True)})
class TransactionsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tenant_id):
        pager = _Page()
        rows = pager.paginate_queryset(
            services.transactions(tenant_id=tenant_id, user=request.user).select_related("order"), request, view=self
        )
        return pager.get_paginated_response(TransactionSerializer(rows, many=True).data)


def _since(raw: str):
    """An ISO time at most two days back; anything else is ignored."""
    try:
        value = parse_datetime(raw or "")
    except ValueError:
        return None
    if value is None:
        return None
    if timezone.is_naive(value):
        value = timezone.make_aware(value)
    now = timezone.now()
    return value if now - timedelta(days=2) <= value <= now else None


@extend_schema(tags=TAG, summary="Clubs I belong to (?since=ISO time adds earned_since)", responses={200: OpenApiTypes.OBJECT})
class MyClubsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        since = _since(request.query_params.get("since", ""))
        out = []
        for a in services.my_clubs(user=request.user, since=since):
            program = a.tenant.loyalty_program
            row = {
                "tenant_id": str(a.tenant_id), "business_name": a.tenant.name, "tenant_slug": a.tenant.slug,
                "points": a.points, "lifetime_points": a.lifetime_points,
                **services.tier_progress(program, a.lifetime_points),
            }
            if since is not None:
                row["earned_since"] = a.earned_since or 0
            out.append(row)
        return Response(out)


@extend_schema(tags=TAG, summary="Spend points on a reward: get a code to show", responses={201: RedemptionSerializer})
class RedeemView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, tenant_id, reward_id):
        row = services.redeem(tenant_id=tenant_id, reward_id=reward_id, user=request.user)
        return Response(RedemptionSerializer(row).data, status=201)


@extend_schema(tags=TAG, summary="Give an unused code back for the points", responses={200: RedemptionSerializer})
class GiveBackView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, redemption_id):
        return Response(RedemptionSerializer(services.give_back(redemption_id=redemption_id, user=request.user)).data)


# ── Console ──────────────────────────────────────────────────────────────────


class ProgramView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=CONSOLE, summary="Club rules", responses={200: ProgramSerializer})
    def get(self, request, tenant_id):
        tenant = services.console_tenant(request.user, tenant_id, services.VIEW, services.MANAGE)
        return Response(ProgramSerializer(services.program_for(tenant)).data)

    @extend_schema(tags=CONSOLE, summary="Save club rules", request=ProgramSerializer, responses={200: ProgramSerializer})
    def put(self, request, tenant_id):
        tenant = services.console_tenant(request.user, tenant_id, services.MANAGE)
        s = ProgramSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        return Response(ProgramSerializer(services.save_program(tenant, dict(s.validated_data))).data)


class StatsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=CONSOLE, summary="Club numbers", responses={200: OpenApiTypes.OBJECT})
    def get(self, request, tenant_id):
        tenant = services.console_tenant(request.user, tenant_id, services.VIEW, services.MANAGE)
        return Response(services.stats(tenant))


class RewardsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=CONSOLE, summary="Rewards", responses={200: RewardSerializer(many=True)})
    def get(self, request, tenant_id):
        tenant = services.console_tenant(request.user, tenant_id, services.VIEW, services.MANAGE)
        from loyalty.models import LoyaltyReward

        return Response(RewardSerializer(LoyaltyReward.objects.filter(tenant=tenant), many=True).data)

    @extend_schema(tags=CONSOLE, summary="Add a reward", request=RewardSerializer, responses={201: RewardSerializer})
    def post(self, request, tenant_id):
        tenant = services.console_tenant(request.user, tenant_id, services.MANAGE)
        s = RewardSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(RewardSerializer(services.save_reward(tenant, dict(s.validated_data))).data, status=201)


class RewardDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=CONSOLE, summary="Change a reward", request=RewardSerializer, responses={200: RewardSerializer})
    def patch(self, request, tenant_id, reward_id):
        tenant = services.console_tenant(request.user, tenant_id, services.MANAGE)
        reward = services.get_reward(tenant, reward_id)
        s = RewardSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        return Response(RewardSerializer(services.save_reward(tenant, dict(s.validated_data), reward)).data)

    @extend_schema(tags=CONSOLE, summary="Switch a reward off (codes already given stay valid)", responses={200: RewardSerializer})
    def delete(self, request, tenant_id, reward_id):
        tenant = services.console_tenant(request.user, tenant_id, services.MANAGE)
        reward = services.get_reward(tenant, reward_id)
        return Response(RewardSerializer(services.save_reward(tenant, {"active": False}, reward)).data)


class CodeLookupView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=CONSOLE, summary="Find a customer's code", request=CodeLookupSerializer, responses={200: RedemptionSerializer})
    def post(self, request, tenant_id):
        tenant = services.console_tenant(request.user, tenant_id, services.VIEW, *services.USE_CODE)
        s = CodeLookupSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(RedemptionSerializer(services.find_code(tenant, s.validated_data["code"])).data)


class UseCodeView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=CONSOLE, summary="Mark a code used", request=UseCodeSerializer, responses={200: RedemptionSerializer})
    def post(self, request, tenant_id, redemption_id):
        tenant = services.console_tenant(request.user, tenant_id, *services.USE_CODE)
        s = UseCodeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        row = services.use_code(tenant, redemption_id, user=request.user, branch_id=s.validated_data.get("branch_id"))
        return Response(RedemptionSerializer(row).data)


class MembersView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=CONSOLE, summary="Club members", responses={200: MemberSerializer(many=True)})
    def get(self, request, tenant_id):
        tenant = services.console_tenant(request.user, tenant_id, services.VIEW, services.MANAGE)
        pager = _Page()
        user_id = request.query_params.get("user", "")
        try:
            user_id = str(uuid.UUID(user_id)) if user_id else ""
        except ValueError:
            user_id = ""
        rows = pager.paginate_queryset(
            services.members(tenant, search=request.query_params.get("search", "")[:60], user_id=user_id or None),
            request, view=self,
        )
        return pager.get_paginated_response(
            MemberSerializer(rows, many=True, context={"program": services.program_for(tenant)}).data
        )


class AdjustView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @extend_schema(tags=CONSOLE, summary="Add or take points by hand", request=AdjustSerializer, responses={200: MemberSerializer})
    def post(self, request, tenant_id, account_id):
        tenant = services.console_tenant(request.user, tenant_id, services.MANAGE)
        s = AdjustSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        account = services.adjust(tenant, account_id, actor=request.user, **s.validated_data)
        return Response(MemberSerializer(account, context={"program": services.program_for(tenant)}).data)
