"""/api/search-history/ — the signed-in customer's own searches.

GET    ?kind=place&scope=where        most used first, then most recent (limit ≤ 20)
POST   {kind, scope, label}           record one use (count + 1)
POST   merge/ {items: [{kind, scope, label, count, lastUsedAt}]}   a guest's cookie history, on sign-in
DELETE <id>/                          forget one
DELETE ?kind=&scope=                  forget all of that list
"""
from __future__ import annotations

from datetime import datetime

from django.db import transaction
from django.db.models import F
from django.urls import path
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from geo.text import norm
from search_history.models import SearchHistoryEntry, SearchKind

SCOPES = {"where", "discover", "menu"}
DEFAULT_LIMIT = 8
MAX_LIMIT = 20
# Rows kept per list; the least used and oldest go first.
MAX_PER_LIST = 50
MAX_MERGE = 60


def serialize(e: SearchHistoryEntry) -> dict:
    return {"id": e.id, "kind": e.kind, "scope": e.scope, "label": e.label, "count": e.count, "lastUsedAt": e.last_used_at.isoformat()}


def _list_params(data) -> tuple[str, str]:
    kind = (data.get("kind") or "").strip()
    scope = (data.get("scope") or "").strip()
    if kind not in SearchKind.values:
        raise ValidationError({"kind": "place or query."})
    if scope not in SCOPES:
        raise ValidationError({"scope": f"One of {', '.join(sorted(SCOPES))}."})
    return kind, scope


def _clean_label(raw) -> tuple[str, str]:
    label = " ".join(str(raw or "").split())[:120]
    key = norm(label)[:120]
    if not key:
        raise ValidationError({"label": "Empty."})
    return label, key


def ranked(user, kind: str, scope: str):
    return SearchHistoryEntry.objects.filter(user=user, kind=kind, scope=scope).order_by("-count", "-last_used_at", "-id")


def record(user, kind: str, scope: str, label: str, *, times: int = 1, at: datetime | None = None) -> SearchHistoryEntry:
    label, key = _clean_label(label)
    at = at or timezone.now()
    with transaction.atomic():
        entry, created = SearchHistoryEntry.objects.select_for_update().get_or_create(
            user=user, kind=kind, scope=scope, key=key,
            defaults={"label": label, "count": max(1, times), "last_used_at": at},
        )
        if not created:
            SearchHistoryEntry.objects.filter(pk=entry.pk).update(
                count=F("count") + max(1, times), label=label, last_used_at=max(at, entry.last_used_at),
            )
            entry.refresh_from_db()
        stale = list(ranked(user, kind, scope).values_list("id", flat=True)[MAX_PER_LIST:])
        if stale:
            SearchHistoryEntry.objects.filter(id__in=stale).delete()
    return entry


class SearchHistoryListAPIView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        kind, scope = _list_params(request.query_params)
        try:
            limit = max(1, min(int(request.query_params.get("limit") or DEFAULT_LIMIT), MAX_LIMIT))
        except ValueError:
            limit = DEFAULT_LIMIT
        return Response({"results": [serialize(e) for e in ranked(request.user, kind, scope)[:limit]]})

    def post(self, request):
        kind, scope = _list_params(request.data)
        entry = record(request.user, kind, scope, request.data.get("label"))
        return Response(serialize(entry), status=status.HTTP_201_CREATED)

    def delete(self, request):
        kind, scope = _list_params(request.query_params)
        deleted, _ = SearchHistoryEntry.objects.filter(user=request.user, kind=kind, scope=scope).delete()
        return Response({"deleted": deleted})


class SearchHistoryDetailAPIView(APIView):
    permission_classes = (IsAuthenticated,)

    def delete(self, request, entry_id: int):
        SearchHistoryEntry.objects.filter(user=request.user, pk=entry_id).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class SearchHistoryMergeAPIView(APIView):
    """A guest's history (kept in a cookie) joins the account on sign-in."""

    permission_classes = (IsAuthenticated,)

    def post(self, request):
        items = request.data.get("items")
        if not isinstance(items, list):
            raise ValidationError({"items": "A list."})
        merged = 0
        for item in items[:MAX_MERGE]:
            if not isinstance(item, dict):
                continue
            try:
                kind, scope = _list_params(item)
                at = parse_datetime(str(item.get("lastUsedAt") or "")) or timezone.now()
                if timezone.is_naive(at):
                    at = timezone.make_aware(at)
                at = min(at, timezone.now())
                times = max(1, min(int(item.get("count") or 1), 100))
                record(request.user, kind, scope, item.get("label"), times=times, at=at)
                merged += 1
            except (ValidationError, ValueError, TypeError):
                continue
        return Response({"merged": merged})


urlpatterns = [
    path("", SearchHistoryListAPIView.as_view(), name="list"),
    path("merge/", SearchHistoryMergeAPIView.as_view(), name="merge"),
    path("<int:entry_id>/", SearchHistoryDetailAPIView.as_view(), name="detail"),
]
