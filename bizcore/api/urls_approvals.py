from django.urls import path

from bizcore.api import views

app_name = "approvals"

t = "tenants/<uuid:tenant_id>/"

urlpatterns = [
    path(f"{t}policies/", views.PoliciesView.as_view(), name="policies"),
    path(f"{t}requests/", views.RequestsView.as_view(), name="requests"),
    path(f"{t}requests/<uuid:request_id>/decide/", views.DecideView.as_view(), name="decide"),
    path(f"{t}requests/<uuid:request_id>/withdraw/", views.WithdrawView.as_view(), name="withdraw"),
]
