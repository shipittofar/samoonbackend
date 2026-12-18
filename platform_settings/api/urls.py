from django.urls import path

from .presets import OwnerPresetListView
from .views import (
    HomepageHeroView,
    PlatformConfigHistoryView,
    PlatformConfigView,
    ReservationRequestPresetsView,
    SiteFooterView,
    StorageConnectionTestView,
    StorageCorsView,
    StorageKeysView,
    StorageSettingsView,
    UploadPoliciesView,
)

app_name = "platform_settings"

urlpatterns = [
    path("homepage/hero/", HomepageHeroView.as_view(), name="homepage-hero"),
    path("footer/", SiteFooterView.as_view(), name="site-footer"),
    path("reservation-requests/", ReservationRequestPresetsView.as_view(), name="reservation-requests"),
    path("storage/", StorageSettingsView.as_view(), name="storage"),
    path("storage/test/", StorageConnectionTestView.as_view(), name="storage-test"),
    path("storage/keys/", StorageKeysView.as_view(), name="storage-keys"),
    path("storage/cors/", StorageCorsView.as_view(), name="storage-cors"),
    path("upload-policies/", UploadPoliciesView.as_view(), name="upload-policies"),
    path("config/", PlatformConfigView.as_view(), name="config"),
    path("config/history/", PlatformConfigHistoryView.as_view(), name="config-history"),
    path("presets/<str:kind>/", OwnerPresetListView.as_view(), name="presets"),
]
