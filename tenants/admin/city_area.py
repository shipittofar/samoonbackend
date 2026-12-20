from django.contrib import admin

from tenants.models import CityArea
from tenants.services.city_areas import fetch_city_area


@admin.register(CityArea)
class CityAreaAdmin(admin.ModelAdmin):
    list_display = ("name", "country_code", "status", "attempts", "fetched_at")
    list_filter = ("status", "country_code")
    search_fields = ("name", "key")
    readonly_fields = ("key", "attempts", "fetched_at", "created_at", "updated_at")
    actions = ["fetch_again"]

    @admin.action(description="Look the border up again")
    def fetch_again(self, request, queryset):
        for area in queryset[:50]:
            fetch_city_area(area)
        self.message_user(request, "Done.")
