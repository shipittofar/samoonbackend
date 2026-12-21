from django.contrib import admin

from search_history.models import SearchHistoryEntry


@admin.register(SearchHistoryEntry)
class SearchHistoryEntryAdmin(admin.ModelAdmin):
    list_display = ("user", "kind", "scope", "label", "count", "last_used_at")
    list_filter = ("kind", "scope")
    search_fields = ("label",)
    raw_id_fields = ("user",)
