from django.contrib import admin

from floorplans.models import Fixture, Floor, FloorPlan, Table


class FloorInline(admin.TabularInline):
    model = Floor
    extra = 0
    fields = ("name", "level", "width_cm", "height_cm", "sort_order")


@admin.register(FloorPlan)
class FloorPlanAdmin(admin.ModelAdmin):
    list_display = ("branch", "version", "updated_by", "updated_at")
    search_fields = ("branch__name", "branch__tenant__name")
    readonly_fields = ("version", "copied_from", "updated_by", "created_at", "updated_at")
    inlines = [FloorInline]


@admin.register(Table)
class TableAdmin(admin.ModelAdmin):
    list_display = ("code", "kind", "seats", "min_party", "max_party", "bookable", "floor", "plan")
    list_filter = ("kind", "bookable")
    search_fields = ("code", "name", "plan__branch__name")


@admin.register(Fixture)
class FixtureAdmin(admin.ModelAdmin):
    list_display = ("kind", "label", "floor")
    list_filter = ("kind",)
