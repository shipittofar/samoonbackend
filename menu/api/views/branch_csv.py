"""A branch's own menu as CSV.

/api/menu/branches/<branch>/csv/<kind>/import/   check (dry run) or import — menu.manage
/api/menu/branches/<branch>/csv/<kind>/export/   download (or ?template=1) — menu.view
<kind> is items | categories | tags.
"""
from __future__ import annotations

from django.http import HttpResponse
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from menu.authorization.branch_menu import (
    RequireBranchMenuManagePermission,
    RequireBranchMenuViewPermission,
)
from menu.services import branch_menu_csv


@extend_schema(
    tags=["Menu - CSV"],
    summary="Check or import a CSV into this branch's menu",
    description=(
        "multipart: file, dry_run (default true), on_existing (skip | update). A dry run reports "
        "every row as create / update / skip / error; an import with any error is refused. "
        "On update, empty cells keep the current value."
    ),
)
class BranchMenuCsvImportView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuManagePermission]
    parser_classes = (MultiPartParser, FormParser)

    def post(self, request, branch_id, kind):
        upload = request.FILES.get("file")
        if upload is None:
            raise ValidationError({"file": "Choose a CSV file."})
        branch = self._menu_branch  # set by RequireBranchMenuManagePermission
        report = branch_menu_csv.check(
            branch=branch, kind=kind, raw=upload.read(),
            on_existing=request.data.get("on_existing") or "skip",
        )
        if str(request.data.get("dry_run", "true")).lower() in ("1", "true", "yes"):
            return Response(branch_menu_csv.public(report))
        result = branch_menu_csv.apply(branch=branch, report=report)
        return Response({**branch_menu_csv.public(report), "result": result})


@extend_schema(tags=["Menu - CSV"], summary="Download this branch's menu (or ?template=1) as CSV")
class BranchMenuCsvExportView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuViewPermission]

    def get(self, request, branch_id, kind):
        template = request.query_params.get("template") in ("1", "true")
        if template:
            body = branch_menu_csv.template(kind)
        else:
            body = branch_menu_csv.export(self._menu_branch, kind)
        name = f"menu-{kind}{'-template' if template else ''}.csv"
        response = HttpResponse(body, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response
