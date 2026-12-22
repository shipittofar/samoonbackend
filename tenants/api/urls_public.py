from django.urls import include, path

from tenants.api.views.business_types import BusinessTypesPublicView
from tenants.api.views.city_boundary import CityAreaListAPIView
from tenants.api.views.discover import DiscoverListAPIView

app_name = "public"

urlpatterns = [
    path(
        "discover/",
        DiscoverListAPIView.as_view(),
        name="discover-list",
    ),
    path("business-types/", BusinessTypesPublicView.as_view(), name="business-types"),
    path("city-areas/", CityAreaListAPIView.as_view(), name="city-areas"),
    path("", include("website_builder.api.urls_public")),
]
