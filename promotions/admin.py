from django.contrib import admin

from promotions.models import Promotion


@admin.register(Promotion)
class PromotionAdmin(admin.ModelAdmin):
    list_display = ("name", "tenant", "type", "active", "start_at", "end_at")
    list_filter = ("type", "active")
    search_fields = ("name", "tenant__name")
