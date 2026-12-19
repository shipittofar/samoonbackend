"""A business's promotions and happy hours (per tenant).

A promotion runs from ``start_at`` (and until ``end_at`` when set), on the
chosen ISO weekdays (1 = Monday … 7 = Sunday; none = every day), and inside
a daily time window when one is set. Weekdays and the time window are read
on the business's own clock (its first active branch's zone, else the
platform's), never the
reader's device.

Promotions are shown on the business and branch pages; they do not change
order prices on their own.
"""
import uuid

from django.db import models


class PromotionType(models.TextChoices):
    PERCENTAGE_DISCOUNT = "percentage_discount", "Percentage discount"
    FIXED_DISCOUNT = "fixed_discount", "Fixed discount"
    BUY_ONE_GET_ONE = "buy_one_get_one", "Buy one get one"
    HAPPY_HOUR = "happy_hour", "Happy hour"


PERCENT_TYPES = (PromotionType.PERCENTAGE_DISCOUNT, PromotionType.HAPPY_HOUR)
AMOUNT_TYPES = (PromotionType.FIXED_DISCOUNT,)


class Promotion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="promotions")
    name = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    type = models.CharField(max_length=30, choices=PromotionType.choices)
    discount_percent = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    # Menu item ids (strings); empty = every item.
    applicable_item_ids = models.JSONField(default=list, blank=True)
    start_at = models.DateTimeField()
    end_at = models.DateTimeField(null=True, blank=True)
    weekdays = models.JSONField(default=list, blank=True)
    time_window_start = models.TimeField(null=True, blank=True)
    time_window_end = models.TimeField(null=True, blank=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["tenant", "active", "start_at"])]

    def __str__(self):
        return self.name
