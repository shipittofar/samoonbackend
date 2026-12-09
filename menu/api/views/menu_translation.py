"""Menu translations for one branch — menu.manage.

/api/menu/branches/<branch>/translations/
  GET   ?language=en                    every entry with its text in that language
  PUT   {language, entries: [{kind, id, name, description}]}   save (empty name removes)
  GET   runs/quote/?language=en&onlyMissing=1   what an AI translation costs now
  POST  runs/  {language, onlyMissing}  start an AI translation (paid up front unless free)
  GET   runs/<id>/                      status and the draft
  POST  runs/<id>/apply/  {entries?}    save the reviewed draft
  POST  runs/<id>/discard/
"""
from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from menu.authorization.branch_menu import RequireBranchMenuManagePermission
from menu.models.menu_translation import MenuTranslation
from menu.services import menu_translation as service


def _flag(value, default=True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("0", "false", "no", "")


class _BranchTranslationView(APIView):
    permission_classes = [IsAuthenticated, RequireBranchMenuManagePermission]

    @property
    def branch(self):
        return self._menu_branch  # set by RequireBranchMenuManagePermission


@extend_schema(tags=["Menu - translations"], summary="Menu text in one language")
class MenuTranslationsView(_BranchTranslationView):
    def get(self, request, branch_id):
        return Response(service.entries(self.branch, request.query_params.get("language")))

    def put(self, request, branch_id):
        result = service.save_entries(self.branch, request.data.get("language"), request.data.get("entries"))
        return Response(result)


@extend_schema(tags=["Menu - translations"], summary="What an AI translation costs now")
class MenuTranslationQuoteView(_BranchTranslationView):
    def get(self, request, branch_id):
        return Response(service.quote(
            self.branch, request.query_params.get("language"),
            only_missing=_flag(request.query_params.get("onlyMissing")),
        ))


@extend_schema(tags=["Menu - translations"], summary="Start an AI translation")
class MenuTranslationRunListView(_BranchTranslationView):
    def post(self, request, branch_id):
        run = service.create_run(
            branch=self.branch, user=request.user, language=request.data.get("language"),
            only_missing=_flag(request.data.get("onlyMissing")),
        )
        return Response(service.serialize_run(run), status=201)


class _RunView(_BranchTranslationView):
    def get_run(self, run_id) -> MenuTranslation:
        run = MenuTranslation.objects.filter(pk=run_id, branch=self.branch).first()
        if run is None:
            raise NotFound()
        return run


@extend_schema(tags=["Menu - translations"], summary="An AI translation and its draft")
class MenuTranslationRunDetailView(_RunView):
    def get(self, request, branch_id, run_id):
        return Response(service.serialize_run(self.get_run(run_id)))


@extend_schema(tags=["Menu - translations"], summary="Save the reviewed AI translation")
class MenuTranslationRunApplyView(_RunView):
    def post(self, request, branch_id, run_id):
        rows = request.data.get("entries") if isinstance(request.data, dict) else None
        run = service.apply_run(branch=self.branch, run_id=run_id, user=request.user, rows=rows)
        return Response(service.serialize_run(run))


@extend_schema(tags=["Menu - translations"], summary="Discard an AI translation")
class MenuTranslationRunDiscardView(_RunView):
    def post(self, request, branch_id, run_id):
        return Response(service.serialize_run(service.discard_run(branch=self.branch, run_id=run_id)))
