"""Platform presets API.

Superusers:     /api/superadmin/presets/<kind>/           list, create
                /api/superadmin/presets/<kind>/<id>/      read, update, delete
Console users:  /api/platform/presets/<kind>/             active presets
                (?business_types=cafe,bar narrows, ?language=fa|en|ar picks the text)
<kind> is working_hours | reservation_rules | website_layout.
"""
from __future__ import annotations

from django.conf import settings
from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from platform_settings.presets import KINDS, TRANSLATION_LANGUAGES, PlatformPreset, clean_data
from superadmin.api.permissions import IsPlatformSuperuser
from tenants.constants.business_type import BusinessType

LANGUAGES = ("fa", "en", "ar")


def _kind(kwargs) -> str:
    kind = kwargs["kind"]
    if kind not in KINDS:
        raise ValidationError({"kind": f"Unknown kind. Use one of: {', '.join(KINDS)}."})
    if kind == "website_layout" and getattr(settings, "WEBSITE_BUILDER_LOCKED", True):
        # Website designs belong to the parked website builder.
        raise PermissionDenied("Website designs are not available yet.")
    return kind


class PresetSerializer(serializers.ModelSerializer):
    business_types = serializers.ListField(
        child=serializers.ChoiceField(choices=BusinessType.choices), required=False, allow_empty=True
    )

    class Meta:
        model = PlatformPreset
        fields = [
            "id", "kind", "name", "description", "translations", "business_types", "is_active",
            "sort_order", "data", "created_at", "updated_at",
        ]
        read_only_fields = ["id", "kind", "created_at", "updated_at"]

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name is required.")
        return value

    def validate_business_types(self, value):
        return list(dict.fromkeys(value or []))

    def validate_translations(self, value):
        if value in (None, ""):
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("translations must be an object.")
        clean = {}
        for language, entry in value.items():
            if language not in TRANSLATION_LANGUAGES or not isinstance(entry, dict):
                raise serializers.ValidationError(f"Use {', '.join(TRANSLATION_LANGUAGES)} with name/description.")
            row = {k: str(entry.get(k) or "").strip()[:2000] for k in ("name", "description") if entry.get(k)}
            if row:
                clean[language] = row
        return clean

    def validate(self, attrs):
        kind = self.context["kind"]
        if "data" in attrs or self.instance is None:
            attrs["data"] = clean_data(kind, attrs.get("data"))
        return attrs


SUPERUSER = [IsAuthenticated, IsPlatformSuperuser]


@extend_schema(tags=["Superadmin - Presets"], summary="Platform presets (list / create)")
class PresetListCreateView(generics.ListCreateAPIView):
    permission_classes = SUPERUSER
    serializer_class = PresetSerializer
    pagination_class = None

    def get_queryset(self):
        return PlatformPreset.objects.filter(kind=_kind(self.kwargs))

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "kind": _kind(self.kwargs)}

    def perform_create(self, serializer):
        serializer.save(kind=_kind(self.kwargs), created_by=self.request.user)


@extend_schema(tags=["Superadmin - Presets"], summary="Platform preset")
class PresetDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = SUPERUSER
    serializer_class = PresetSerializer

    def get_object(self):
        return get_object_or_404(PlatformPreset, pk=self.kwargs["preset_id"], kind=_kind(self.kwargs))

    def get_serializer_context(self):
        return {**super().get_serializer_context(), "kind": _kind(self.kwargs)}


@extend_schema(
    tags=["Platform - Presets"],
    summary="Ready-made settings an owner can apply",
    description="Active presets of a kind; ?business_types= (comma-separated) narrows, ?language= picks the text.",
)
class OwnerPresetListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, kind):
        kind = _kind({"kind": kind})
        types = [t for t in request.query_params.get("business_types", "").split(",") if t]
        language = request.query_params.get("language") or request.headers.get("Accept-Language", "")
        language = language.split(",")[0].split("-")[0].strip().lower()
        language = language if language in LANGUAGES else "fa"
        rows = []
        for preset in PlatformPreset.objects.filter(kind=kind, is_active=True):
            if not preset.offered_to(types):
                continue
            name, description = preset.localized(language)
            rows.append({"id": str(preset.id), "name": name, "description": description, "data": preset.data})
        return Response(rows)
