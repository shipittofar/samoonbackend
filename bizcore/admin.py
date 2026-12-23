"""Looking only: these change through their services, never by hand."""
from django.contrib import admin

from bizcore import models
from wallet.admin import ReadOnlyAdmin


@admin.register(models.BusinessModule)
class BusinessModuleAdmin(ReadOnlyAdmin):
    list_display = ("tenant", "module", "status", "version")
    list_filter = ("module", "status")


@admin.register(models.BusinessAudit)
class BusinessAuditAdmin(ReadOnlyAdmin):
    list_display = ("id", "tenant", "action", "actor", "approved_by", "reason", "created_at")
    list_filter = ("action",)


@admin.register(models.EventDelivery)
class EventDeliveryAdmin(ReadOnlyAdmin):
    list_display = ("id", "event", "consumer", "status", "attempts", "next_try_at")
    list_filter = ("status", "consumer")


for model in (models.LegalEntity, models.ApprovalPolicy, models.ApprovalRequest):
    admin.site.register(model, ReadOnlyAdmin)
