from django.urls import path

from floorplans.api import views

app_name = "floorplans"

console = "console/tenants/<uuid:tenant_id>/"

urlpatterns = [
    path("branches/<uuid:branch_id>/", views.PublicLayoutView.as_view(), name="public"),
    path("tables/<uuid:table_id>/", views.PublicTableView.as_view(), name="public-table"),
    path("platform-defaults/", views.PlatformDefaultsView.as_view(), name="platform-defaults"),
    path("console/defaults/", views.ConsoleDefaultsView.as_view(), name="console-defaults"),
    path(console, views.ConsoleBranchesView.as_view(), name="console-branches"),
    path(f"{console}branches/<uuid:branch_id>/", views.ConsoleLayoutView.as_view(), name="console-layout"),
    path(f"{console}branches/<uuid:branch_id>/copy/", views.ConsoleCopyView.as_view(), name="console-copy"),
    path(f"{console}branches/<uuid:branch_id>/live/", views.ConsoleLiveView.as_view(), name="console-live"),
    path(f"{console}branches/<uuid:branch_id>/timeline/", views.ConsoleTimelineView.as_view(), name="console-timeline"),
    path(f"{console}branches/<uuid:branch_id>/stats/", views.ConsoleStatsView.as_view(), name="console-stats"),
    path(f"{console}branches/<uuid:branch_id>/qr-codes/", views.ConsoleTableQrCodesView.as_view(), name="console-qr-codes"),
    path(
        f"{console}branches/<uuid:branch_id>/tables/<uuid:table_id>/qr-code/regenerate/",
        views.ConsoleTableQrRegenerateView.as_view(),
        name="console-qr-regenerate",
    ),
]
