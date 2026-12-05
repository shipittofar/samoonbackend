"""Reviews API.

Business (``/api/tenants/<tenant>/reviews/``):
  GET   ./                     published reviews + rating breakdown (anyone);
                               ?status=all|hidden|spam for those with reviews.view
  POST  ./                     write or update my review (signed-in customers);
                               photoAssetIds: up to 4 of my review_photo uploads
  GET   ./rating/              rating breakdown
  GET   ./analytics/           numbers for the console (reviews.view)
  GET   ./external/            links to reviews on other sites (anyone)
  PUT   ./external/            replace those links (reviews.manage)
  POST|PATCH|DELETE ./<id>/reply/   the business's public reply (reviews.manage)
  POST  ./<id>/helpful/        "this helped me" (signed in, once per person)
  PATCH ./<id>/moderate/       {status: published|hidden|spam, pinned} (reviews.manage)
  PATCH ./<id>/photos/<photo>/ {hidden} one photo (reviews.manage)
Branch: GET /api/tenants/<tenant>/branches/<branch>/reviews/rating/
Menu item: GET /api/menu/items/<item>/reviews/ ; POST /api/reviews/ {menu_item_id, rating, comment}
"""
from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from menu.models import MenuItem
from reviews import services
from tenants.models import Branch

TAGS = ["Reviews"]


class ReviewWriteThrottle(UserRateThrottle):
    scope = "review_write"


class _OpenReads(APIView):
    """Reads are public (the public site shows reviews); writes need sign-in."""

    def get_permissions(self):
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [AllowAny()]
        return [IsAuthenticated()]


@extend_schema(tags=TAGS, summary="Reviews of a business (list) / write my review")
class TenantReviewsView(_OpenReads):
    def get_throttles(self):
        return [ReviewWriteThrottle()] if self.request.method == "POST" else super().get_throttles()

    def get(self, request, tenant_id):
        return Response(services.list_reviews(tenant_id=tenant_id, user=request.user, params=request.query_params))

    def post(self, request, tenant_id):
        review, created = services.write_review(user=request.user, tenant_id=tenant_id, data=request.data)
        return Response(services.review_dict(review), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


@extend_schema(tags=TAGS, summary="Rating breakdown of a business")
class TenantRatingView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, tenant_id):
        from reviews.models import Review

        return Response(services.breakdown(Review.objects.filter(tenant_id=tenant_id)))


@extend_schema(tags=TAGS, summary="Rating breakdown of a branch")
class BranchRatingView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, tenant_id, branch_id):
        from reviews.models import Review

        if not Branch.objects.filter(pk=branch_id, tenant_id=tenant_id).exists():
            return Response({"detail": "Branch not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(services.breakdown(Review.objects.filter(tenant_id=tenant_id, branch_id=branch_id)))


@extend_schema(tags=TAGS, summary="Review numbers for the console")
class TenantReviewAnalyticsView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, tenant_id):
        return Response(services.analytics(user=request.user, tenant_id=tenant_id))


@extend_schema(tags=TAGS, summary="The business's reply to a review")
class ReviewReplyView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, tenant_id, review_id):
        review = services.reply(user=request.user, tenant_id=tenant_id, review_id=review_id, text=str(request.data.get("text") or ""))
        return Response(services.review_dict(review, manage=True))

    patch = post

    def delete(self, request, tenant_id, review_id):
        review = services.reply(user=request.user, tenant_id=tenant_id, review_id=review_id, text=None)
        return Response(services.review_dict(review, manage=True))


@extend_schema(tags=TAGS, summary="Mark a review as helpful (once per person)")
class ReviewHelpfulView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, tenant_id, review_id):
        return Response({"helpfulCount": services.mark_helpful(user=request.user, tenant_id=tenant_id, review_id=review_id)})


@extend_schema(tags=TAGS, summary="Publish, hide or mark a review as spam; pin it")
class ReviewModerateView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, tenant_id, review_id):
        pinned = request.data.get("pinned")
        review = services.moderate(
            user=request.user, tenant_id=tenant_id, review_id=review_id,
            status=request.data.get("status"), pinned=None if pinned is None else bool(pinned),
        )
        return Response(services.review_dict(review, manage=True))


@extend_schema(tags=TAGS, summary="Hide or show one photo of a review")
class ReviewPhotoView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, tenant_id, review_id, photo_id):
        review = services.hide_photo(
            user=request.user, tenant_id=tenant_id, review_id=review_id, photo_id=photo_id,
            hidden=bool(request.data.get("hidden", True)),
        )
        return Response(services.review_dict(review, manage=True))


@extend_schema(tags=TAGS, summary="Links to the business's reviews on other sites")
class ExternalReviewLinksView(_OpenReads):
    def get(self, request, tenant_id):
        return Response(services.external_links(tenant_id=tenant_id, branch_id=request.query_params.get("branch_id")))

    def put(self, request, tenant_id):
        links = request.data.get("links") if isinstance(request.data, dict) else request.data
        return Response(services.replace_external_links(user=request.user, tenant_id=tenant_id, links=links))


@extend_schema(tags=TAGS, summary="Reviews of a menu item")
class ItemReviewsView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, item_id):
        return Response(services.item_reviews(item_id))


@extend_schema(tags=TAGS, summary="Review a menu item")
class ItemReviewCreateView(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ReviewWriteThrottle]

    def post(self, request):
        item = MenuItem.all_objects.select_related("branch").filter(pk=request.data.get("menu_item_id")).first()
        if item is None:
            return Response({"menu_item_id": ["Menu item not found."]}, status=status.HTTP_400_BAD_REQUEST)
        review, created = services.write_review(user=request.user, tenant_id=item.branch.tenant_id, data=request.data)
        return Response(services.item_review_dict(review), status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)
