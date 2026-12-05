from django.urls import path

from reviews import views

app_name = "reviews"

# Mounted at /api/tenants/<uuid:tenant_id>/reviews/
tenant_urlpatterns = [
    path("", views.TenantReviewsView.as_view(), name="tenant-reviews"),
    path("rating/", views.TenantRatingView.as_view(), name="tenant-rating"),
    path("analytics/", views.TenantReviewAnalyticsView.as_view(), name="tenant-review-analytics"),
    path("external/", views.ExternalReviewLinksView.as_view(), name="external-links"),
    path("<uuid:review_id>/reply/", views.ReviewReplyView.as_view(), name="review-reply"),
    path("<uuid:review_id>/helpful/", views.ReviewHelpfulView.as_view(), name="review-helpful"),
    path("<uuid:review_id>/moderate/", views.ReviewModerateView.as_view(), name="review-moderate"),
    path("<uuid:review_id>/photos/<uuid:photo_id>/", views.ReviewPhotoView.as_view(), name="review-photo"),
]
