"""Menu scans (AI reads photos of a printed menu) for one branch — menu.manage.

/api/menu/branches/<branch>/imports/
  GET   status/                  free photos left, daily failures, price, credit, limits
  GET   quote/?pages=N&source=   what a scan of N units (photos, PDF pages, voice minutes) costs now
  GET   ./                       open scans (+ closed ones when history is visible)
  POST  ./                       {source: photos, pages: [upload ids, purpose menu_scan]}
                                 {source: pdf | excel, file: upload id (purpose menu_source)}
                                 {source: voice, file, seconds}
                                 {source: text, text} · {source: link, url, ownPage: true}  → queued
  GET   hidden/?import=<id>      how many scanned items customers do not see yet
  POST  hidden/                  {import?} show them all (of one scan, or of the branch)
  GET   <id>/                    the draft and photo links
  PATCH <id>/                    {draft, version} → refreshed draft (409 if version is stale)
  POST  <id>/apply/              {version, visible} → written to the menu
  POST  <id>/discard/
  POST  <id>/retry/              read again after a failure on the platform side
"""
from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from django.db.models import Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from menu.authorization.branch_menu import RequireBranchMenuManagePermission
from menu.models.menu_import import OPEN_STATUSES, MenuImport
from menu.services.menu_import import billing, service

# A closed scan stays visible to the branch this long even without history access,
# so the person who applied it sees the result.
RECENT = timedelta(days=1)


class _BranchScanView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuManagePermission]

    @property
    def branch(self):
        return self._menu_branch  # set by RequireBranchMenuManagePermission

    def visible(self):
        qs = MenuImport.objects.filter(branch=self.branch).select_related("created_by", "applied_by")
        if billing.owners_see_history(self.branch.tenant_id):
            return qs
        return qs.filter(Q(status__in=OPEN_STATUSES) | Q(closed_at__gte=timezone.now() - RECENT))

    def get_visible(self, import_id) -> MenuImport:
        row = self.visible().filter(pk=import_id).first()
        if row is None:
            raise NotFound()
        return row


@extend_schema(tags=["Menu - scan"], summary="Scan allowances for this branch")
class MenuScanStatusView(_BranchScanView):
    def get(self, request, branch_id):
        data = billing.status(self.branch)
        data["countryCode"] = self.branch.country_code
        data["historyVisible"] = billing.owners_see_history(self.branch.tenant_id)
        return Response(data)


@extend_schema(tags=["Menu - scan"], summary="What a scan of N photos costs now")
class MenuScanQuoteView(_BranchScanView):
    def get(self, request, branch_id):
        try:
            pages = int(request.query_params.get("pages", 1))
        except ValueError:
            raise ValidationError({"pages": "Whole number."})
        source = request.query_params.get("source") or "photos"
        if source not in billing.SOURCES:
            raise ValidationError({"source": "Unknown source."})
        return Response(billing.quote(self.branch, max(1, min(pages, 50)), source))


@extend_schema(tags=["Menu - scan"], summary="List or start menu scans")
class MenuScanListView(_BranchScanView):
    def get(self, request, branch_id):
        rows = self.visible()[:100]
        return Response({"results": [service.serialize(r) for r in rows],
                         "historyVisible": billing.owners_see_history(self.branch.tenant_id)})

    def post(self, request, branch_id):
        source = request.data.get("source") or "photos"
        pages = request.data.get("pages")
        if source == "photos" and not isinstance(pages, list):
            raise ValidationError({"pages": "A list of uploaded photo ids."})
        text = request.data.get("text")
        own_page = request.data.get("ownPage")
        row = service.create(
            branch=self.branch, user=request.user, source=str(source), asset_ids=pages if isinstance(pages, list) else None,
            asset_id=request.data.get("file"), text=text if isinstance(text, str) else "",
            url=str(request.data.get("url") or ""), seconds=request.data.get("seconds"),
            own_page=own_page is True or str(own_page).lower() in ("1", "true", "yes"),
        )
        return Response(service.serialize(row, detail=True), status=201)


@extend_schema(tags=["Menu - scan"], summary="Scanned items hidden from customers; show them all")
class MenuScanHiddenItemsView(_BranchScanView):
    @staticmethod
    def _import_id(value):
        if not value:
            return None
        try:
            return UUID(str(value))
        except ValueError:
            raise ValidationError({"import": "Not a scan id."})

    def get(self, request, branch_id):
        import_id = self._import_id(request.query_params.get("import"))
        return Response({"count": service.hidden_items(self.branch, import_id).count()})

    def post(self, request, branch_id):
        import_id = self._import_id(request.data.get("import"))
        return Response({"shown": service.show_hidden_items(branch=self.branch, import_id=import_id)})


@extend_schema(tags=["Menu - scan"], summary="A menu scan's draft; edit it")
class MenuScanDetailView(_BranchScanView):
    def get(self, request, branch_id, import_id):
        return Response(service.serialize(self.get_visible(import_id), detail=True))

    def patch(self, request, branch_id, import_id):
        self.get_visible(import_id)
        row = service.update_draft(branch=self.branch, import_id=import_id, draft=request.data.get("draft"),
                                   version=request.data.get("version"))
        return Response(service.serialize(row, detail=True))


@extend_schema(tags=["Menu - scan"], summary="Add a reviewed draft to the menu")
class MenuScanApplyView(_BranchScanView):
    def post(self, request, branch_id, import_id):
        self.get_visible(import_id)
        visible = str(request.data.get("visible", "false")).lower() in ("1", "true", "yes")
        row = service.apply(branch=self.branch, import_id=import_id, user=request.user,
                            version=request.data.get("version"), visible=visible)
        return Response(service.serialize(row, detail=True))


@extend_schema(tags=["Menu - scan"], summary="Discard a draft")
class MenuScanDiscardView(_BranchScanView):
    def post(self, request, branch_id, import_id):
        self.get_visible(import_id)
        row = service.discard(branch=self.branch, import_id=import_id, user=request.user)
        return Response(service.serialize(row))


@extend_schema(tags=["Menu - scan"], summary="Read a scan again after a platform-side failure")
class MenuScanRetryView(_BranchScanView):
    def post(self, request, branch_id, import_id):
        self.get_visible(import_id)
        row = service.retry(branch=self.branch, import_id=import_id)
        return Response(service.serialize(row))


# ── Platform superusers ──────────────────────────────────────────────────────
#   GET      /api/menu/admin/imports/?tenant=&branch=&status=&from=&to=&page=
#   GET      /api/menu/admin/imports/<id>/         with photos and the AI's raw answer
#   GET/PUT  /api/menu/admin/scan-settings/        prices, free photos, limits, history visibility

def _superuser_classes():
    from superadmin.api.permissions import IsPlatformSuperuser

    return [IsAuthenticated, IsPlatformSuperuser]


@extend_schema(tags=["Menu - scan (platform)"], summary="Every menu scan, newest first")
class AdminMenuScanListView(APIView):
    def get_permissions(self):
        return [p() for p in _superuser_classes()]

    def get(self, request):
        params = request.query_params
        qs = MenuImport.objects.select_related("tenant", "branch", "created_by", "applied_by")
        for name, field in (("tenant", "tenant_id"), ("branch", "branch_id"), ("status", "status")):
            if params.get(name):
                qs = qs.filter(**{field: params[name]})
        if params.get("from"):
            qs = qs.filter(created_at__date__gte=params["from"])
        if params.get("to"):
            qs = qs.filter(created_at__date__lte=params["to"])
        if params.get("search"):
            term = params["search"].strip()
            qs = qs.filter(Q(tenant__name__icontains=term) | Q(branch__name__icontains=term))
        try:
            page = max(1, int(params.get("page", 1)))
        except ValueError:
            page = 1
        size = 25
        return Response({
            "results": [service.serialize(r, platform=True) for r in qs[(page - 1) * size: page * size]],
            "count": qs.count(), "page": page, "pageSize": size,
        })


@extend_schema(tags=["Menu - scan (platform)"], summary="One menu scan with photos and raw answer")
class AdminMenuScanDetailView(APIView):
    def get_permissions(self):
        return [p() for p in _superuser_classes()]

    def get(self, request, import_id):
        row = MenuImport.objects.select_related("tenant", "branch").filter(pk=import_id).first()
        if row is None:
            raise NotFound()
        return Response(service.serialize(row, detail=True, platform=True))


@extend_schema(tags=["Menu - scan (platform)"], summary="Menu scan prices, allowances and history visibility")
class AdminMenuScanSettingsView(APIView):
    def get_permissions(self):
        return [p() for p in _superuser_classes()]

    def get(self, request):
        return Response(billing.get_settings())

    def put(self, request):
        return Response(billing.save_settings(request.data or {}, actor=request.user))
