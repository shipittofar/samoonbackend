from django.urls import path

from floorplans.api import views

app_name = "floorplans"

console = "console/tenants/<uuid:tenant_id>/"

urlpatterns = [
    path("branches/<uuid:branch_id>/", views.PublicLayoutView.as_view(), name="public"),
    path(console, views.ConsoleBranchesView.as_view(), name="console-branches"),
    path(f"{console}branches/<uuid:branch_id>/", views.ConsoleLayoutView.as_view(), name="console-layout"),
    path(f"{console}branches/<uuid:branch_id>/copy/", views.ConsoleCopyView.as_view(), name="console-copy"),
]
