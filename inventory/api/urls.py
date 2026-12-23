from django.urls import path

from inventory.api import views

app_name = "inventory"

t = "tenants/<uuid:tenant_id>/"

urlpatterns = [
    path(f"{t}sites/", views.SitesView.as_view(), name="sites"),
    path(f"{t}sites/<uuid:site_id>/moves/", views.MovesView.as_view(), name="moves"),
]
