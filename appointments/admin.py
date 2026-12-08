from django.contrib import admin

from appointments.models import Appointment, BranchAppointmentSettings, Provider


@admin.register(Provider)
class ProviderAdmin(admin.ModelAdmin):
    list_display = ("name", "title", "branch", "is_active")
    list_filter = ("is_active",)
    search_fields = ("name", "branch__name")


@admin.register(Appointment)
class AppointmentAdmin(admin.ModelAdmin):
    list_display = ("service_name", "provider", "branch", "starts_at", "status")
    list_filter = ("status",)
    search_fields = ("guest_name", "guest_phone", "service_name")
    readonly_fields = ("ends_at", "reminder_sent_at", "created_at", "updated_at")


admin.site.register(BranchAppointmentSettings)
