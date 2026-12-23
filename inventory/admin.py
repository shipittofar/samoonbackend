"""Looking only: stock changes through its services, never by hand."""
from django.contrib import admin

from inventory import models
from wallet.admin import ReadOnlyAdmin


@admin.register(models.StockMove)
class StockMoveAdmin(ReadOnlyAdmin):
    list_display = ("id", "document", "kind", "site", "item", "location", "qty", "value", "posted_at")
    list_filter = ("kind",)
    list_select_related = ("document", "site", "item", "location")


@admin.register(models.StockDocument)
class StockDocumentAdmin(ReadOnlyAdmin):
    list_display = ("id", "type", "number", "status", "site", "needs_review", "posted_at")
    list_filter = ("type", "status", "needs_review")
    list_select_related = ("site",)


for model in (models.StockSite, models.ValuationPool, models.StorageLocation, models.StockItem, models.StockLot,
              models.StockCost, models.StockBalance, models.StockDiscrepancy):
    admin.site.register(model, ReadOnlyAdmin)
