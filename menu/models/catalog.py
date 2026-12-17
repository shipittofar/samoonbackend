"""Platform catalog: ready-made categories, items, tags and extra groups.

Platform superusers build it once in their console; owners pick what they
need from "suggestions" and it is COPIED into their branch (the copy records
``source_catalog_id``, so the owner can change it freely and the same entry
is never added twice). Nothing here is visible to customers directly.

``name`` / ``description`` are the base (Persian) text; ``translations``
holds the other console languages: ``{"en": {"name", "description"}, "ar": {...}}``.
``business_types`` empty = offered to every kind of business.
"""
from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models

from menu.models.extra_group import ExtraGroupSelectionType

TRANSLATION_LANGUAGES = ("en", "ar")


class CatalogEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default="")
    translations = models.JSONField(default=dict, blank=True)
    business_types = models.JSONField(
        default=list, blank=True, help_text="Business types this is offered to; empty = all."
    )
    is_active = models.BooleanField(default=True, help_text="Only active entries are suggested to owners.")
    sort_order = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True
        ordering = ["sort_order", "name"]

    def __str__(self) -> str:
        return self.name

    def localized(self, language: str | None) -> tuple[str, str]:
        """(name, description) in ``language``, falling back to the base text."""
        entry = (self.translations or {}).get(language or "") or {}
        return (entry.get("name") or self.name, entry.get("description") or self.description)

    def all_names(self) -> set[str]:
        """Lower-cased names in every language — a branch row with any of
        them is the same thing (a hand-made "Latte" = the catalog's "لاته")."""
        names = {self.name}
        names.update((entry or {}).get("name") or "" for entry in (self.translations or {}).values())
        return {n.strip().lower() for n in names if n and n.strip()}

    def offered_to(self, business_types) -> bool:
        mine = set(self.business_types or [])
        return not mine or not business_types or bool(mine & set(business_types))


def _image_field():
    return models.ForeignKey(
        "uploads.UploadAsset", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
        help_text="Picture (purpose catalog_image); owners get their own copy when they add the entry.",
    )


class CatalogCategory(CatalogEntry):
    image_asset = _image_field()

    class Meta(CatalogEntry.Meta):
        db_table = "menu_catalog_category"


class CatalogTag(CatalogEntry):
    icon = models.CharField(max_length=16, blank=True, default="")
    color = models.CharField(max_length=7, blank=True, default="")
    image_asset = _image_field()

    class Meta(CatalogEntry.Meta):
        db_table = "menu_catalog_tag"


class CatalogExtraGroup(CatalogEntry):
    """An option group (e.g. "Milk": whole / oat / almond) with its extras in
    ``extras``: ``[{"name", "price", "translations": {"en": {"name"}}}]``."""

    selection_type = models.CharField(
        max_length=20, choices=ExtraGroupSelectionType.choices, default=ExtraGroupSelectionType.SINGLE
    )
    required = models.BooleanField(default=False)
    min_selection = models.PositiveIntegerField(default=0)
    max_selection = models.PositiveIntegerField(default=1)
    extras = models.JSONField(default=list, blank=True)

    class Meta(CatalogEntry.Meta):
        db_table = "menu_catalog_extra_group"


class CatalogItem(CatalogEntry):
    category = models.ForeignKey(
        CatalogCategory, on_delete=models.PROTECT, related_name="items",
        help_text="The category the item lands in when an owner adds it.",
    )
    suggested_price = models.DecimalField(
        max_digits=12, decimal_places=2, default=0,
        help_text="Shown to the owner when adding; they set their own price.",
    )
    calories = models.PositiveIntegerField(null=True, blank=True)
    preparation_time = models.PositiveIntegerField(null=True, blank=True)
    tags = models.ManyToManyField(CatalogTag, blank=True, related_name="items")
    extra_groups = models.ManyToManyField(CatalogExtraGroup, blank=True, related_name="items")
    image_asset = _image_field()

    class Meta(CatalogEntry.Meta):
        db_table = "menu_catalog_item"


class MenuPicture(CatalogEntry):
    """A ready-made picture suggested to whoever adds a menu item.

    It is suggested when its name (any language) or one of its ``keywords``
    fits the item's name, or one of its ``category_words`` fits the item's
    category (see menu.services.picture_library). ``business_types`` narrows
    it to the businesses it is meant for; empty = all."""

    keywords = models.JSONField(
        default=list, blank=True, help_text="Other names of what is in the picture, in any language."
    )
    category_words = models.JSONField(
        default=list, blank=True, help_text="Names of the menu categories this picture suits, in any language."
    )
    image_asset = _image_field()

    class Meta(CatalogEntry.Meta):
        db_table = "menu_picture"
