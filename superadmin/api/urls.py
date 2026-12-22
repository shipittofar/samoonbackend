from django.urls import path

from menu.api.views.catalog import (
    CatalogCsvExportView,
    CatalogCsvImportView,
    CatalogDetailView,
    CatalogListCreateView,
)
from monitoring.api import ServerHistoryView, ServerRoutesView, ServerStatusView
from menu.api.views.pictures import MenuPictureDetailView, MenuPictureListCreateView
from tenants.api.views.type_pictures import TypePictureDetailView, TypePictureListView
from tenants.api.views.amenities import (
    AmenityDetailView,
    AmenityListView,
    AmenityReorderView,
    AmenityTranslateView,
)
from tenants.api.views.business_types import (
    BusinessTypeDetailView,
    BusinessTypeListView,
    BusinessTypeReorderView,
    BusinessTypeTranslateView,
    CategoryCreateView,
    CategoryDetailView,
    CategoryReorderView,
)
from platform_settings.api.presets import PresetDetailView, PresetListCreateView

from . import views

app_name = "superadmin"

urlpatterns = [
    # Server status page (read-only)
    path("monitoring/", ServerStatusView.as_view(), name="monitoring"),
    path("monitoring/history/", ServerHistoryView.as_view(), name="monitoring-history"),
    path("monitoring/routes/", ServerRoutesView.as_view(), name="monitoring-routes"),
    path("overview/", views.OverviewView.as_view(), name="overview"),
    path("stats/", views.PlatformStatsView.as_view(), name="stats"),
    path("tenants/", views.TenantListView.as_view(), name="tenant-list"),
    path("tenants/<uuid:tenant_id>/", views.TenantDetailView.as_view(), name="tenant-detail"),
    path("business-requests/", views.BusinessRequestListView.as_view(), name="business-request-list"),
    path(
        "business-requests/<uuid:request_id>/approve/",
        views.BusinessRequestApproveView.as_view(),
        name="business-request-approve",
    ),
    path(
        "business-requests/<uuid:request_id>/reject/",
        views.BusinessRequestRejectView.as_view(),
        name="business-request-reject",
    ),
    path("menu-templates/", views.MenuTemplateListCreateView.as_view(), name="menu-template-list"),
    path(
        "menu-templates/<uuid:template_id>/",
        views.MenuTemplateDetailView.as_view(),
        name="menu-template-detail",
    ),
    # Platform catalog (kind: categories | items | tags | extra-groups)
    path("catalog/<str:kind>/import/", CatalogCsvImportView.as_view(), name="catalog-csv-import"),
    path("catalog/<str:kind>/export/", CatalogCsvExportView.as_view(), name="catalog-csv-export"),
    path("catalog/<str:kind>/", CatalogListCreateView.as_view(), name="catalog-list"),
    path("catalog/<str:kind>/<uuid:entry_id>/", CatalogDetailView.as_view(), name="catalog-detail"),
    # Ready-made pictures suggested for menu items
    path("menu-pictures/", MenuPictureListCreateView.as_view(), name="menu-picture-list"),
    path("menu-pictures/<uuid:picture_id>/", MenuPictureDetailView.as_view(), name="menu-picture-detail"),
    path("type-pictures/", TypePictureListView.as_view(), name="type-picture-list"),
    path("type-pictures/<str:business_type>/", TypePictureDetailView.as_view(), name="type-picture-detail"),
    # Branch amenities per business type
    path("amenities/", AmenityListView.as_view(), name="amenity-list"),
    path("amenities/reorder/", AmenityReorderView.as_view(), name="amenity-reorder"),
    path("amenities/translate/", AmenityTranslateView.as_view(), name="amenity-translate"),
    path("amenities/<int:amenity_id>/", AmenityDetailView.as_view(), name="amenity-detail"),
    # Business types and their categories
    path("business-types/", BusinessTypeListView.as_view(), name="business-type-list"),
    path("business-types/reorder/", BusinessTypeReorderView.as_view(), name="business-type-reorder"),
    path("business-types/translate/", BusinessTypeTranslateView.as_view(), name="business-type-translate"),
    path("business-types/<int:type_id>/", BusinessTypeDetailView.as_view(), name="business-type-detail"),
    path("business-types/<int:type_id>/categories/", CategoryCreateView.as_view(), name="business-category-create"),
    path(
        "business-types/<int:type_id>/categories/reorder/",
        CategoryReorderView.as_view(),
        name="business-category-reorder",
    ),
    path("business-categories/<int:category_id>/", CategoryDetailView.as_view(), name="business-category-detail"),
    # Ready-made settings (kind: working_hours | reservation_rules | website_layout)
    path("presets/<str:kind>/", PresetListCreateView.as_view(), name="preset-list"),
    path("presets/<str:kind>/<uuid:preset_id>/", PresetDetailView.as_view(), name="preset-detail"),
]
