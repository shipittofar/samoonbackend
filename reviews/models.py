"""Reviews.

``Review`` — a customer's rating (1–5) and words about a business, optionally
for one branch and/or one menu item. One review per customer per
(business, branch, item): writing again updates it. ``verified_visit`` is set
when the customer has a finished order or reservation there.

``ExternalReviewLink`` — where the business is reviewed elsewhere (Google
Maps, TripAdvisor, Balad…). The owner gives the link and, optionally, the
rating and count shown there; those numbers are the owner's and are shown as
such, never mixed into the rating customers give here.
"""
from __future__ import annotations

import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class ReviewStatus(models.TextChoices):
    PUBLISHED = "published", "Published"
    HIDDEN = "hidden", "Hidden"
    SPAM = "spam", "Spam"


class VisitType(models.TextChoices):
    DINE_IN = "dine_in", "Dine in"
    TAKEAWAY = "takeaway", "Takeaway"
    DELIVERY = "delivery", "Delivery"


class Review(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="reviews")
    branch = models.ForeignKey("tenants.Branch", on_delete=models.SET_NULL, null=True, blank=True, related_name="reviews")
    menu_item = models.ForeignKey("menu.MenuItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="reviews")
    order = models.ForeignKey("orders.Order", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="reviews")
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    title = models.CharField(max_length=120, blank=True, default="")
    comment = models.TextField(blank=True, default="")
    visit_date = models.DateField(null=True, blank=True)
    visit_type = models.CharField(max_length=20, choices=VisitType.choices, blank=True, default="")
    language = models.CharField(max_length=8, blank=True, default="")
    status = models.CharField(max_length=20, choices=ReviewStatus.choices, default=ReviewStatus.PUBLISHED, db_index=True)
    verified_visit = models.BooleanField(default=False)
    pinned = models.BooleanField(default=False)
    helpful_count = models.PositiveIntegerField(default=0)
    reply_text = models.TextField(blank=True, default="")
    reply_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    replied_at = models.DateTimeField(null=True, blank=True)
    reply_updated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "review"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "status", "created_at"]),
            models.Index(fields=["branch", "status"]),
            models.Index(fields=["menu_item", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.rating}★ {self.tenant_id} by {self.customer_id}"


class ReviewHelpfulVote(models.Model):
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="helpful_votes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "review_helpful_vote"
        constraints = [models.UniqueConstraint(fields=["review", "user"], name="review_helpful_once_per_user")]


class ReviewPhoto(models.Model):
    """A photo the customer added to their review (upload purpose review_photo).
    The business may hide one photo without hiding the whole review."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name="photos")
    asset = models.ForeignKey("uploads.UploadAsset", on_delete=models.SET_NULL, null=True, related_name="+")
    hidden = models.BooleanField(default=False)
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "review_photo"
        ordering = ["sort_order", "created_at"]


class ExternalPlatform(models.TextChoices):
    GOOGLE = "google", "Google Maps"
    TRIPADVISOR = "tripadvisor", "TripAdvisor"
    BALAD = "balad", "Balad"
    NESHAN = "neshan", "Neshan"
    SNAPPFOOD = "snappfood", "SnappFood"
    FOURSQUARE = "foursquare", "Foursquare"
    YELP = "yelp", "Yelp"
    FACEBOOK = "facebook", "Facebook"
    INSTAGRAM = "instagram", "Instagram"
    OTHER = "other", "Other"


class ExternalReviewLink(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="external_review_links")
    branch = models.ForeignKey("tenants.Branch", on_delete=models.CASCADE, null=True, blank=True, related_name="external_review_links")
    platform = models.CharField(max_length=20, choices=ExternalPlatform.choices)
    label = models.CharField(max_length=60, blank=True, default="", help_text="Name shown for 'other'.")
    url = models.URLField(max_length=500)
    rating = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True,
                                 validators=[MinValueValidator(0), MaxValueValidator(5)])
    review_count = models.PositiveIntegerField(null=True, blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "review_external_link"
        ordering = ["sort_order", "platform"]
