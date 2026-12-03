"""Ready-made menus that platform superusers prepare per business type.

A ready-made menu is a chosen set of menu-library items (menu.models.catalog);
their library categories give it its sections. Owners see the menus for their
business type in the console menu page, tick what they want, set prices and
add them to one or more branches. Applying copies the items (with their
categories, tags, option groups and pictures) exactly like "Suggestions";
nothing stays linked to the template.

``content`` is the old self-contained JSON form, kept only as a record: the
migration that introduced ``catalog_items`` turned it into library entries.
"""
import uuid

from django.conf import settings
from django.db import models

from tenants.constants.business_type import BusinessType


class MenuTemplate(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    business_type = models.CharField(max_length=30, choices=BusinessType.choices, db_index=True)
    is_active = models.BooleanField(default=True, help_text="Only active templates are offered to owners.")
    catalog_items = models.ManyToManyField(
        "menu.CatalogItem", blank=True, related_name="templates",
        help_text="Menu-library items in this ready-made menu.",
    )
    # Legacy (before the menu library): {"categories": [{"name", "items": [...]}]}.
    content = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "menu_template"
        ordering = ["business_type", "name"]

    def __str__(self) -> str:
        return f"{self.name} ({self.get_business_type_display()})"

    @property
    def item_count(self) -> int:
        return self.catalog_items.count()

    @property
    def category_count(self) -> int:
        return self.catalog_items.values("category_id").distinct().count()
