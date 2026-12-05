from django.contrib import admin

from reviews.models import ExternalReviewLink, Review


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ("tenant", "branch", "menu_item", "rating", "status", "verified_visit", "created_at")
    list_filter = ("status", "rating", "verified_visit")
    search_fields = ("comment", "title", "tenant__name")
    raw_id_fields = ("tenant", "branch", "menu_item", "order", "customer", "reply_by")


@admin.register(ExternalReviewLink)
class ExternalReviewLinkAdmin(admin.ModelAdmin):
    list_display = ("tenant", "platform", "rating", "review_count", "updated_at")
    list_filter = ("platform",)
    raw_id_fields = ("tenant", "branch", "updated_by")
