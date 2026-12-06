from django.urls import path

from analytics.api import views

app_name = "analytics"

urlpatterns = [
    path("summary/", views.SummaryView.as_view(), name="summary"),
    path("revenue/", views.RevenueView.as_view(), name="revenue"),
    path("reservations/", views.ReservationsView.as_view(), name="reservations"),
    path("menu/", views.MenuView.as_view(), name="menu"),
    path("branches/<uuid:branch_id>/", views.BranchView.as_view(), name="branch"),
]
