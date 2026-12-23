from django.urls import path

from bizcore.api import views

app_name = "modules"

t = "tenants/<uuid:tenant_id>/"

urlpatterns = [
    path(t, views.ModulesView.as_view(), name="list"),
    path(f"{t}history/", views.HistoryView.as_view(), name="history"),
    path(f"{t}<slug:module>/", views.ModuleView.as_view(), name="detail"),
]
