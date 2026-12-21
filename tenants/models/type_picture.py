"""The picture a business card shows when the business has no cover of its own.

One per business type, chosen by platform superusers. A type without one
falls back to the built-in drawing on the site."""
from __future__ import annotations

from django.db import models

from tenants.constants.business_type import BusinessType


class BusinessTypePicture(models.Model):
    business_type = models.CharField(max_length=32, choices=BusinessType.choices, unique=True)
    image_asset = models.ForeignKey(
        "uploads.UploadAsset", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        help_text="Picture (purpose catalog_image).",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "tenants_business_type_picture"
        ordering = ["business_type"]

    def __str__(self) -> str:
        return self.business_type
