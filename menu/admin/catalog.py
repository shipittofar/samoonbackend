from django.contrib import admin

from menu.models import CatalogCategory, CatalogExtraGroup, CatalogItem, CatalogTag, MenuPicture


@admin.register(CatalogCategory, CatalogTag, CatalogExtraGroup, MenuPicture)
class CatalogEntryAdmin(admin.ModelAdmin):
    list_display = ("name", "is_active", "sort_order", "updated_at")
    list_filter = ("is_active",)
    search_fields = ("name",)


@admin.register(CatalogItem)
class CatalogItemAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "suggested_price", "is_active", "updated_at")
    list_filter = ("is_active", "category")
    search_fields = ("name",)
    filter_horizontal = ("tags", "extra_groups")
