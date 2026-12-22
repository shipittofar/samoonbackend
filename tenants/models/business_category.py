"""Business types and the categories a business of each type picks from.

A business type ("restaurant") names its own category section ("Cuisine")
and owns its categories ("Italian"). A business links to the categories it
chose (``TenantCategory``). A branch may carry its own choice
(``BranchCategory``); a branch without one shows the business's.

``BusinessTypeRecord.slug`` is the value kept in ``Tenant.business_types``
and everywhere else a type is named, so it never changes. Names are kept per
language, like amenities. Amenities are a separate list (models/amenity.py).
Rules and lookups: ``tenants.categories``.
"""
from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import models


def _clear_cache() -> None:
    from tenants.categories import clear_cache

    clear_cache()


class _Cached(models.Model):
    """Drops the cached catalog whenever a row changes."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        _clear_cache()

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        _clear_cache()
        return result


class BusinessTypeRecord(_Cached):
    slug = models.SlugField(max_length=30, unique=True, help_text="Stable id stored on businesses, e.g. restaurant.")
    names = models.JSONField(default=dict, blank=True, help_text='{"fa": "...", "en": "...", "ar": "..."}')
    category_labels = models.JSONField(
        default=dict, blank=True, help_text='Title of the category section: {"en": "Cuisine", ...}',
    )
    icon = models.CharField(max_length=16, blank=True, default="", help_text="Emoji.")
    is_active = models.BooleanField(default=True, help_text="Off: new businesses cannot choose it.")
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "business_type"
        ordering = ["sort_order", "slug"]
        verbose_name = "business type"

    def __str__(self) -> str:
        return (self.names or {}).get("en") or self.slug


class BusinessCategory(_Cached):
    business_type = models.ForeignKey(BusinessTypeRecord, on_delete=models.PROTECT, related_name="categories")
    slug = models.SlugField(max_length=64)
    names = models.JSONField(default=dict, blank=True, help_text='{"fa": "...", "en": "...", "ar": "..."}')
    is_active = models.BooleanField(
        default=True, help_text="Off: nobody can newly choose it; businesses that have it keep it.",
    )
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "business_category"
        ordering = ["business_type", "sort_order", "slug"]
        verbose_name_plural = "business categories"
        constraints = [
            models.UniqueConstraint(fields=["business_type", "slug"], name="unique_category_slug_per_type"),
        ]

    def __str__(self) -> str:
        return (self.names or {}).get("en") or self.slug


class _CategoryLink(models.Model):
    class Meta:
        abstract = True

    def _types(self) -> list[str]:
        raise NotImplementedError

    def clean(self):
        """Django admin; the API validates in tenants.categories."""
        types = self._types()
        if self.category_id and types and self.category.business_type.slug not in types:
            raise ValidationError({"category": "This category belongs to another business type."})


class TenantCategory(_CategoryLink):
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="category_links")
    category = models.ForeignKey(BusinessCategory, on_delete=models.PROTECT, related_name="tenant_links")

    class Meta:
        db_table = "tenant_business_category"
        constraints = [models.UniqueConstraint(fields=["tenant", "category"], name="unique_tenant_category")]

    def _types(self):
        return self.tenant.business_types or []


class BranchCategory(_CategoryLink):
    branch = models.ForeignKey("tenants.Branch", on_delete=models.CASCADE, related_name="category_links")
    category = models.ForeignKey(BusinessCategory, on_delete=models.PROTECT, related_name="branch_links")

    class Meta:
        db_table = "branch_business_category"
        constraints = [models.UniqueConstraint(fields=["branch", "category"], name="unique_branch_category")]

    def _types(self):
        return self.branch.tenant.business_types or []


class BusinessRequestCategory(_CategoryLink):
    """What an applicant chose; copied to the business on approval."""

    request = models.ForeignKey("tenants.BusinessRequest", on_delete=models.CASCADE, related_name="category_links")
    category = models.ForeignKey(BusinessCategory, on_delete=models.PROTECT, related_name="request_links")

    class Meta:
        db_table = "business_request_category"
        constraints = [models.UniqueConstraint(fields=["request", "category"], name="unique_request_category")]

    def _types(self):
        return [self.request.business_type]
