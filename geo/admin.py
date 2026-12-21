from django.contrib import admin

from geo.models import City, Province


@admin.register(Province)
class ProvinceAdmin(admin.ModelAdmin):
    list_display = ("code", "country_code", "name_en", "name_fa")
    list_filter = ("country_code",)
    search_fields = ("code", "name_en", "name_fa")


@admin.register(City)
class CityAdmin(admin.ModelAdmin):
    list_display = ("id", "name_fa", "name_en", "country_code", "province", "population", "time_zone")
    list_filter = ("country_code",)
    search_fields = ("name_en", "name_fa", "search")
    raw_id_fields = ("province",)
