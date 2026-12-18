from drf_spectacular.utils import extend_schema
from django.shortcuts import get_object_or_404
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from access.authorization import RequirePermission
from superadmin.api.permissions import IsPlatformSuperuser
from tenants.models import Tenant
from platform_settings.services import homepage_hero, platform_config, reservation_requests, site_footer, storage_secrets, storage_settings


@extend_schema(tags=["Platform - Homepage"])
class HomepageHeroView(APIView):
    """GET: public (the marketplace home page reads it; 404 until a superuser
    saves one, and the site then shows its built-in default).
    PUT: platform superusers only; replaces the whole hero."""

    def get_permissions(self):
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [AllowAny()]
        return [IsPlatformSuperuser()]

    def perform_authentication(self, request):
        # The public read never looks at the user, so an expired token sent by
        # a visitor's browser must not turn the home page hero into a 401.
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        super().perform_authentication(request)

    def get(self, request):
        hero = homepage_hero.get_hero()
        if hero is None:
            return Response({"detail": "The homepage hero has not been configured."}, status=404)
        return Response(hero)

    def put(self, request):
        return Response(homepage_hero.save_hero(user=request.user, data=request.data))


class _PublicReadMixin:
    """GET is public and never authenticates (a stale token must not break
    the site); writes are platform-superuser only."""

    def get_permissions(self):
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [AllowAny()]
        return [IsPlatformSuperuser()]

    def perform_authentication(self, request):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        super().perform_authentication(request)


@extend_schema(tags=["Platform - Configuration"])
class PlatformConfigView(_PublicReadMixin, APIView):
    """Platform-level overrides of Platform Configuration fields.

    GET (public): ``{"overrides": {fieldId: value}}``.
    PUT (superusers): ``{"changes": [{"fieldId", "value"} | {"fieldId", "reset": true}], "reason"}``
    applies all changes or none, logs each, and returns the new overrides.
    """

    def get(self, request):
        response = Response({"overrides": platform_config.get_overrides()})
        response["Cache-Control"] = "no-store"
        return response

    def put(self, request):
        return Response({"overrides": platform_config.save_overrides(user=request.user, data=request.data)})


@extend_schema(tags=["Platform - Configuration"])
class PlatformConfigHistoryView(APIView):
    """Change log (superusers only). ``?field=<fieldId>&limit=100``."""

    permission_classes = [IsPlatformSuperuser]

    def get(self, request):
        try:
            limit = int(request.query_params.get("limit", 100))
        except ValueError:
            limit = 100
        field_id = request.query_params.get("field") or None
        return Response({"results": platform_config.history(field_id=field_id, limit=limit)})


@extend_schema(tags=["Tenant - Configuration"])
class TenantConfigView(APIView):
    """A business's values for tenant-level Platform Configuration fields.

    GET (public, like the storefront settings it feeds): ``{"overrides": {fieldId: value}}``.
    PUT (settings.manage on the business — owners, settings managers,
    platform superusers): same body as /api/platform/config/.
    """

    def get_permissions(self):
        if self.request.method in ("GET", "HEAD", "OPTIONS"):
            return [AllowAny()]
        return [IsAuthenticated(), RequirePermission("settings.manage")()]

    def perform_authentication(self, request):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        super().perform_authentication(request)

    def get(self, request, tenant_id):
        tenant = get_object_or_404(Tenant, id=tenant_id)
        response = Response({"overrides": platform_config.get_tenant_overrides(tenant.id)})
        response["Cache-Control"] = "no-store"
        return response

    def put(self, request, tenant_id):
        tenant = get_object_or_404(Tenant, id=tenant_id)
        return Response({"overrides": platform_config.save_tenant_overrides(user=request.user, tenant=tenant, data=request.data)})


@extend_schema(tags=["Tenant - Configuration"])
class TenantConfigHistoryView(APIView):
    """A business's configuration change log (settings.view). ``?field=&limit=``."""

    permission_classes = [IsAuthenticated, RequirePermission("settings.view")]

    def get(self, request, tenant_id):
        tenant = get_object_or_404(Tenant, id=tenant_id)
        try:
            limit = int(request.query_params.get("limit", 100))
        except ValueError:
            limit = 100
        field_id = request.query_params.get("field") or None
        return Response({"results": platform_config.history(field_id=field_id, limit=limit, tenant_id=tenant.id)})


@extend_schema(tags=["Platform - Footer"])
class SiteFooterView(_PublicReadMixin, APIView):
    """GET (public): {"footer": the saved footer or null, "stats": live numbers}.
    With footer null the site shows its built-in footer.
    PUT (platform superusers): replace the whole footer. DELETE: back to built-in."""

    def get(self, request):
        return Response({"footer": site_footer.get_footer(), "stats": site_footer.live_stats()})

    def put(self, request):
        return Response({"footer": site_footer.save_footer(user=request.user, data=request.data), "stats": site_footer.live_stats()})

    def delete(self, request):
        site_footer.reset_footer()
        return Response({"footer": None, "stats": site_footer.live_stats()})

@extend_schema(tags=["Platform - Reservations"])
class ReservationRequestPresetsView(_PublicReadMixin, APIView):
    """Suggested special requests on the reservation page.

    GET (public): {"presets": [...], "customized": bool}; the built-in list
    until a superuser saves one. Guests see the enabled ones.
    PUT (platform superusers): {"presets": [...]} replaces the list.
    DELETE: back to the built-in list."""

    def get(self, request):
        presets, customized = reservation_requests.get_presets()
        return Response({"presets": presets, "customized": customized})

    def put(self, request):
        return Response({"presets": reservation_requests.save_presets(user=request.user, data=request.data), "customized": True})

    def delete(self, request):
        reservation_requests.reset_presets()
        presets, _ = reservation_requests.get_presets()
        return Response({"presets": presets, "customized": False})


@extend_schema(tags=["Platform - Storage"])
class UploadPoliciesView(_PublicReadMixin, APIView):
    """GET (public): the upload rules in use per purpose (size, file types,
    picture size) and the review photo limit, so the browser can check a file
    before sending it. The server checks every upload again."""

    def get(self, request):
        response = Response(storage_settings.policies())
        response["Cache-Control"] = "public, max-age=60"
        return response


@extend_schema(tags=["Platform - Storage"])
class StorageSettingsView(APIView):
    """Upload and object-storage settings (platform superusers only).

    GET: saved settings, the connection in use, defaults, and whether the
    storage keys are set in the server .env (never the keys themselves).
    PUT: ``{"settings": {...}, "reason": "", "force": false}`` replaces them;
    a new bucket/endpoint/region must pass a connection test unless forced.
    DELETE: back to the built-in defaults.
    """

    permission_classes = [IsPlatformSuperuser]

    def get(self, request):
        response = Response(storage_settings.admin_view())
        response["Cache-Control"] = "no-store"
        return response

    def put(self, request):
        before = storage_settings.connection()
        value = storage_settings.save(user=request.user, data=request.data)
        after = storage_settings.effective_connection(value.get("connection") or {})
        body = storage_settings.admin_view()
        if any(before[k] != after[k] for k in ("endpointUrl", "bucketName", "region")):
            # A new bucket has no CORS: set it so uploads from the website work.
            body["corsSetup"] = storage_settings.ensure_cors(user=request.user, conn=after)
        return Response(body)

    def delete(self, request):
        storage_settings.reset(user=request.user)
        return Response(storage_settings.admin_view())


@extend_schema(tags=["Platform - Storage"])
class StorageConnectionTestView(APIView):
    """POST (superusers): try a connection with the server .env keys.
    Body: optional ``{"connection": {endpointUrl, bucketName, region}}`` to
    test before saving; empty = the connection in use."""

    permission_classes = [IsPlatformSuperuser]

    def post(self, request):
        raw = (request.data or {}).get("connection") if isinstance(request.data, dict) else None
        conn = storage_settings.connection()
        if raw:
            conn.update({k: v for k, v in storage_settings._connection(raw).items() if v})
        return Response(storage_settings.check_connection(conn))


@extend_schema(tags=["Platform - Storage"])
class StorageCorsView(APIView):
    """The bucket's CORS (platform superusers only): whether the website may
    upload to the bucket in use. GET: the state. POST: set it (rules already on
    the bucket are kept; the website's rule is added)."""

    permission_classes = [IsPlatformSuperuser]

    def get(self, request):
        response = Response(storage_settings.cors_status())
        response["Cache-Control"] = "no-store"
        return response

    def post(self, request):
        return Response(storage_settings.apply_cors(user=request.user))

@extend_schema(tags=["Platform - Storage"])
class StorageKeysView(APIView):
    """Object-storage keys (platform superusers only). Write-only.

    PUT ``{"accessKey", "secretKey", "force": false, "reason": ""}`` saves both
    keys encrypted, after they open the bucket in use (unless forced).
    DELETE removes them: the server .env keys are used again.
    Both answer with the storage page view, which never contains a key.
    """

    permission_classes = [IsPlatformSuperuser]

    def put(self, request):
        conn = storage_settings.connection()
        storage_secrets.save(
            user=request.user,
            data=request.data,
            check=lambda access, secret: storage_settings.check_connection(conn, keys=(access, secret)),
        )
        body = storage_settings.admin_view()
        keys = (str(request.data.get("accessKey") or "").strip(), str(request.data.get("secretKey") or "").strip())
        body["corsSetup"] = storage_settings.ensure_cors(user=request.user, conn=conn, keys=keys)
        response = Response(body)
        response["Cache-Control"] = "no-store"
        return response

    def delete(self, request):
        storage_secrets.clear(user=request.user)
        response = Response(storage_settings.admin_view())
        response["Cache-Control"] = "no-store"
        return response
