from django.db import models
import uuid

from core.utils.slug import assign_unique_slug
from core.models import WebPImageMixin


class MenuCategory(WebPImageMixin, models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    branch = models.ForeignKey(
        "tenants.Branch",
        on_delete=models.CASCADE,
        related_name="categories",
    )

    name = models.CharField(max_length=255)

    slug = models.SlugField(
        max_length=255,
        blank=True,
        unique=True,
    )

    description = models.TextField(
        blank=True
    )
    # Other languages of name/description: {"en": {"name": "...", "description": "..."}}
    # (menu.i18n). The public menu shows them for ?lang=; blank falls back to name.
    translations = models.JSONField(default=dict, blank=True)

    # Off: customers see neither the category nor its items (menu.selectors.item_visibility).
    is_active = models.BooleanField(default=True)

    image = models.ImageField(
        upload_to="menu_categories/",
        blank=True,
        null=True,
        max_length=512,
    )
    image_asset = models.ForeignKey(
        "uploads.UploadAsset", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )

    # Platform catalog entry this was copied from (owner may edit it freely).
    source_catalog_id = models.UUIDField(null=True, blank=True, db_index=True, editable=False)
    # The menu scan (MenuImport) this came from, if any.
    source_import_id = models.UUIDField(null=True, blank=True, db_index=True, editable=False)
    sort_order = models.PositiveIntegerField(
        default=0
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    def save(self, *args, **kwargs):
        assign_unique_slug(self, MenuCategory)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["sort_order"]
        db_table = "menu_category"

        verbose_name = "Category"
        verbose_name_plural = "Categories"
