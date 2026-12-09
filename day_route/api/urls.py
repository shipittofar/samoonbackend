from django.urls import path

from day_route.api import views

app_name = "day_route"

urlpatterns = [
    path("", views.DayRouteView.as_view(), name="route"),
]
