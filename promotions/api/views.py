"""Promotions, addressed as the frontend does: ``/api/promotions/...?tenantId=<uuid>``.

Reading is public (guests see switched-on promotions; staff with
promotions.view/manage see all). Changing needs promotions.manage.
"""
from drf_spectacular.utils import extend_schema
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from promotions import services
from promotions.api.serializers import PromotionWriteSerializer, promotion_out
from promotions.models import Promotion

TAG = ["Promotions"]


@extend_schema(tags=TAG, summary="A business's promotions (?tenantId=); POST creates one")
class PromotionListView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        tenant = services.tenant_from_request(request)
        return Response([promotion_out(p) for p in services.visible(request.user, tenant)])

    def post(self, request):
        tenant = services.tenant_from_request(request)
        services.require(request.user, tenant.id, services.MANAGE)
        s = PromotionWriteSerializer(data=request.data, context={"tenant": tenant})
        s.is_valid(raise_exception=True)
        return Response(promotion_out(s.save_to(Promotion(tenant=tenant))), status=201)


@extend_schema(tags=TAG, summary="Promotions running now on the business's clock (?tenantId=)")
class ActivePromotionsView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        tenant = services.tenant_from_request(request)
        return Response([promotion_out(p) for p in services.running(tenant)])


@extend_schema(tags=TAG, summary="One promotion (?tenantId=); PATCH changes it")
class PromotionDetailView(APIView):
    permission_classes = [permissions.AllowAny]

    def get(self, request, promotion_id):
        tenant = services.tenant_from_request(request)
        return Response(promotion_out(services.get(request.user, tenant, promotion_id)))

    def patch(self, request, promotion_id):
        tenant = services.tenant_from_request(request)
        services.require(request.user, tenant.id, services.MANAGE)
        promotion = services.get(request.user, tenant, promotion_id)
        s = PromotionWriteSerializer(promotion, data=request.data, partial=True, context={"tenant": tenant})
        s.is_valid(raise_exception=True)
        return Response(promotion_out(s.save_to(promotion)))


@extend_schema(tags=TAG, summary="Switch a promotion on (?tenantId=)")
class ActivatePromotionView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request, promotion_id):
        tenant = services.tenant_from_request(request)
        services.require(request.user, tenant.id, services.MANAGE)
        promotion = services.get(request.user, tenant, promotion_id)
        promotion.active = True
        promotion.save(update_fields=["active", "updated_at"])
        return Response(promotion_out(promotion))
