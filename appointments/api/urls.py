from django.urls import path

from appointments.api import views

app_name = "appointments"

console = "console/tenants/<uuid:tenant_id>/"

urlpatterns = [
    path("", views.MyAppointmentsView.as_view(), name="mine"),
    path("branches/<uuid:branch_id>/catalog/", views.CatalogView.as_view(), name="catalog"),
    path("available-times/", views.AvailableTimesView.as_view(), name="available-times"),
    path("<uuid:appointment_id>/cancel/", views.CancelView.as_view(), name="cancel"),
    path("<uuid:appointment_id>/reschedule/", views.RescheduleView.as_view(), name="reschedule"),
    path("<uuid:appointment_id>/status/", views.StatusView.as_view(), name="status"),
    path(console, views.ConsoleListView.as_view(), name="console-list"),
    path(f"{console}<uuid:appointment_id>/", views.ConsoleDetailView.as_view(), name="console-detail"),
    path(f"{console}branches/<uuid:branch_id>/providers/", views.ProvidersView.as_view(), name="providers"),
    path(
        f"{console}branches/<uuid:branch_id>/providers/<uuid:provider_id>/",
        views.ProviderDetailView.as_view(),
        name="provider-detail",
    ),
    path(f"{console}branches/<uuid:branch_id>/settings/", views.SettingsView.as_view(), name="settings"),
]
