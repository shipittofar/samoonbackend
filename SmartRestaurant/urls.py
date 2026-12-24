# project/urls.py
from django.conf import settings
from django.contrib import admin
from django.urls import path, include
from django.urls.resolvers import URLPattern, URLResolver
from rest_framework.decorators import api_view, renderer_classes
from rest_framework.renderers import BrowsableAPIRenderer, JSONRenderer
from rest_framework.response import Response
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularSwaggerView,
    SpectacularRedocView,
)


def list_urls(patterns, prefix=""):
    urls = []
    for pattern in patterns:
        if isinstance(pattern, URLPattern):
            full_path = prefix + str(pattern.pattern)
            if not full_path.startswith("admin"):
                urls.append(full_path)
        elif isinstance(pattern, URLResolver):
            new_prefix = prefix + str(pattern.pattern)
            urls.extend(list_urls(pattern.url_patterns, new_prefix))
    return urls


@api_view(["GET"])
@renderer_classes([BrowsableAPIRenderer, JSONRenderer])
def api_root(request, format=None):
    from django.urls import get_resolver

    resolver = get_resolver()
    all_urls = sorted(set(list_urls(resolver.url_patterns)))

    grouped = {}
    for u in all_urls:
        full_path = f"/{u}"
        segments = full_path.strip("/").split("/")
        group = segments[0] if segments[0] else "root"

        if "<" in full_path:
            value = full_path
        else:
            value = request.build_absolute_uri(full_path)

        grouped.setdefault(group, {})[full_path] = value

    return Response({
        "docs": request.build_absolute_uri("/api/docs/"),
        "schema": request.build_absolute_uri("/api/schema/"),
        "endpoints": grouped,
    })


from reviews.urls import tenant_urlpatterns as reviews_tenant_urls
from reviews.views import BranchRatingView, ItemReviewCreateView, ItemReviewsView

urlpatterns = [
    path("", api_root, name="api-root"),

    path('admin/', admin.site.urls),

    path('api/core/', include('core.api.urls')),

    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('api/docs/', SpectacularSwaggerView.as_view(url_name='schema')),
    path('api/redoc/', SpectacularRedocView.as_view(url_name='schema')),

    path('qr/<slug:code>/', include(('tenants.api.urls_qr', 'qr'), namespace='qr')),
    path('api/public/', include('tenants.api.urls_public', namespace='public')),
    # Reviews (reviews app): before the broader tenant / menu includes below.
    path('api/tenants/<uuid:tenant_id>/reviews/', include((reviews_tenant_urls, 'reviews'), namespace='reviews')),
    path('api/tenants/<uuid:tenant_id>/branches/<uuid:branch_id>/reviews/rating/', BranchRatingView.as_view(), name='branch-review-rating'),
    path('api/menu/items/<uuid:item_id>/reviews/', ItemReviewsView.as_view(), name='item-reviews'),
    path('api/reviews/', ItemReviewCreateView.as_view(), name='item-review-create'),
    path('api/tenants/<uuid:tenant_id>/', include('platform_settings.api.urls_tenant', namespace='tenant_config')),
    path('api/tenants/', include('tenants.api.urls', namespace='tenants')),
    # Platform superuser console API
    path('api/superadmin/', include('superadmin.api.urls', namespace='superadmin')),
    path('api/platform/', include('platform_settings.api.urls', namespace='platform_settings')),
    path('api/notifications/', include(('notifications.api', 'notifications'), namespace='notifications')),
    path('api/geo/', include(('geo.api', 'geo'), namespace='geo')),
    path('api/search-history/', include(('search_history.api', 'search_history'), namespace='search_history')),
    path('api/currencies/', include(('currencies.api', 'currencies'), namespace='currencies')),
    path('api/wallet/', include(('wallet.api', 'wallet'), namespace='wallet')),
    path('api/settlement/', include(('settlement.api', 'settlement'), namespace='settlement')),
    path('api/ai/', include(('ai.api', 'ai'), namespace='ai')),
    path('api/admin/analytics/', include('analytics.api.urls', namespace='analytics')),
    path('api/branches/', include('tenants.api.urls_branches', namespace='branches')),
    path('api/menu/', include('menu.api.urls', namespace='menu')),

    path('api/uploads/', include(('uploads.api.urls', 'uploads'), namespace='uploads')),
    path('api/orders/', include('orders.api.urls', namespace='orders')),
    path('api/reservations/', include('reservations.api.urls', namespace='reservations')),
    path('api/appointments/', include('appointments.api.urls', namespace='appointments')),
    path('api/floor-plans/', include('floorplans.api.urls', namespace='floorplans')),
    path('api/loyalty/', include('loyalty.api.urls', namespace='loyalty')),
    path('api/referrals/', include('referrals.api.urls', namespace='referrals')),
    path('api/promotions/', include('promotions.api.urls', namespace='promotions')),
    path('api/day-route/', include('day_route.api.urls', namespace='day_route')),

    path('api/auth/', include('accounts.api.urls', namespace='accounts')),
    path('api/users/', include('accounts.api.urls_users', namespace='users')),
    path('api/permissions/', include('access.api.urls_permissions', namespace='access-permissions')),
    path('api/authorization/', include('access.api.urls', namespace='access')),
    # Compatibility aliases — same views as /api/authorization/ (no duplicated logic).
    path('api/access/', include(('access.api.urls', 'access'), namespace='access-compat')),
]

if settings.INVENTORY_INSTALLED:
    urlpatterns += [
        path('api/modules/', include('bizcore.api.urls_modules', namespace='modules')),
        path('api/approvals/', include('bizcore.api.urls_approvals', namespace='approvals')),
        path('api/inventory/', include('inventory.api.urls', namespace='inventory')),
    ]
