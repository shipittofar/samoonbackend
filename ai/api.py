"""/api/ai/ — AI providers (platform superusers only).

  GET/POST          admin/providers/                list / add
  GET/PATCH/DELETE  admin/providers/<id>/           one provider (apiKey is write-only)
  GET               admin/providers/for-country/?country=AE   which providers would serve it, in order

API keys are stored encrypted and never returned: only their last 4 characters.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from django.shortcuts import get_object_or_404
from django.urls import path
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ai.engines import EngineError, get_engine
from ai.models import ALL_COUNTRIES, AIProvider, ProviderKind
from superadmin.api.permissions import IsPlatformSuperuser
from tenants.countries import COUNTRIES

# The only hosts a GapGPT key is ever sent to (the second is its CDN).
GAPGPT_HOSTS = {"api.gapgpt.ir", "api.gapapi.com"}


def _can_transcribe(p: AIProvider) -> bool:
    try:
        return get_engine(p).can_transcribe()
    except EngineError:
        return False


def serialize(p: AIProvider) -> dict:
    return {
        "id": str(p.id),
        "name": p.name,
        "kind": p.kind,
        "model": p.model,
        "baseUrl": p.base_url,
        "hasApiKey": bool(p.api_key_encrypted),
        "apiKeyHint": p.api_key_hint,
        "countries": p.countries or [],
        "priority": p.priority,
        "isActive": p.is_active,
        "options": p.options or {},
        "canTranscribe": _can_transcribe(p),
        "timeoutSeconds": p.timeout_seconds,
        "costPerImage": None if p.cost_per_image is None else format(p.cost_per_image.normalize(), "f"),
        "costCurrency": p.cost_currency,
        "createdAt": p.created_at.isoformat() if p.created_at else None,
        "updatedAt": p.updated_at.isoformat() if p.updated_at else None,
    }


def _gapgpt_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host in GAPGPT_HOSTS


def _apply(provider: AIProvider, data: dict, *, creating: bool) -> AIProvider:
    errors: dict = {}
    if "name" in data or creating:
        name = str(data.get("name") or "").strip()[:100]
        if not name:
            errors["name"] = "Required."
        provider.name = name
    if "kind" in data or creating:
        if data.get("kind") not in ProviderKind.values:
            errors["kind"] = f"One of {', '.join(ProviderKind.values)}."
        else:
            provider.kind = data["kind"]
    if "model" in data or creating:
        model = str(data.get("model") or "").strip()[:120]
        if not model:
            errors["model"] = "Required."
        provider.model = model
    if "baseUrl" in data:
        url = str(data.get("baseUrl") or "").strip()[:200]
        if url and not url.startswith("https://"):
            errors["baseUrl"] = "Must start with https://"
        provider.base_url = url
    if provider.kind == ProviderKind.OPENAI_COMPATIBLE and not provider.base_url:
        errors["baseUrl"] = "Required for an OpenAI-compatible API."
    if provider.kind == ProviderKind.GAPGPT and provider.base_url and not _gapgpt_url(provider.base_url):
        # The key is GapGPT's: never send it to another host.
        errors["baseUrl"] = "A GapGPT address (api.gapgpt.ir or api.gapapi.com), or empty."
    if "countries" in data:
        raw = data.get("countries")
        if not isinstance(raw, list):
            errors["countries"] = 'A list of country codes, or ["*"] for all.'
        else:
            codes = list(dict.fromkeys(str(c).strip().upper() for c in raw if str(c).strip()))
            unknown = [c for c in codes if c != ALL_COUNTRIES and c not in COUNTRIES]
            if unknown:
                errors["countries"] = f"Unknown country codes: {', '.join(unknown)}."
            provider.countries = codes
    if "priority" in data:
        try:
            provider.priority = max(0, min(int(data["priority"]), 1000))
        except (TypeError, ValueError):
            errors["priority"] = "Whole number."
    if "isActive" in data:
        provider.is_active = bool(data["isActive"])
    if "options" in data:
        if not isinstance(data["options"], dict):
            errors["options"] = "An object."
        else:
            provider.options = data["options"]
    if "timeoutSeconds" in data:
        try:
            provider.timeout_seconds = max(10, min(int(data["timeoutSeconds"]), 900))
        except (TypeError, ValueError):
            errors["timeoutSeconds"] = "Whole number of seconds."
    if "costPerImage" in data:
        raw = data.get("costPerImage")
        try:
            provider.cost_per_image = None if raw in (None, "") else Decimal(str(raw))
        except InvalidOperation:
            errors["costPerImage"] = "Not a number."
    if "costCurrency" in data:
        provider.cost_currency = str(data.get("costCurrency") or "").upper()[:10]
    key = data.get("apiKey")
    if key:
        key = str(key).strip()
        if any(ch.isspace() for ch in key) or not key.isascii():
            errors["apiKey"] = "The key has spaces or unusual characters in it: paste only the key."
        else:
            provider.set_api_key(key)
    elif creating:
        errors["apiKey"] = "Required."
    if errors:
        raise ValidationError(errors)
    provider.save()
    return provider


class _Admin(APIView):
    permission_classes = [IsAuthenticated, IsPlatformSuperuser]


class ProvidersView(_Admin):
    def get(self, request):
        return Response({
            "results": [serialize(p) for p in AIProvider.objects.all()],
            "kinds": [{"value": v, "label": label} for v, label in ProviderKind.choices],
        })

    def post(self, request):
        provider = _apply(AIProvider(created_by=request.user), request.data or {}, creating=True)
        return Response(serialize(provider), status=201)


class ProviderView(_Admin):
    def get(self, request, provider_id):
        return Response(serialize(get_object_or_404(AIProvider, id=provider_id)))

    def patch(self, request, provider_id):
        provider = get_object_or_404(AIProvider, id=provider_id)
        return Response(serialize(_apply(provider, request.data or {}, creating=False)))

    def delete(self, request, provider_id):
        provider = get_object_or_404(AIProvider, id=provider_id)
        provider.delete()  # scans keep the provider's name and model as text
        return Response(status=204)


def _test_image() -> bytes:
    """A small picture with a word on it: shows whether the model takes images."""
    import io

    from PIL import Image, ImageDraw

    picture = Image.new("RGB", (240, 80), "white")
    ImageDraw.Draw(picture).text((20, 30), "MENU TEST 42", fill="black")
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue()


TEST_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}, "text": {"type": "string"}},
    "required": ["ok", "text"],
    "additionalProperties": False,
}


class ProviderTestView(_Admin):
    """One small real request (a picture + JSON answer), the way menu scans call it."""

    def post(self, request, provider_id):
        import time

        from ai.engines import ImageInput
        from ai.secrets import SecretUnreadable

        provider = get_object_or_404(AIProvider, id=provider_id)
        started = time.monotonic()
        try:
            result = get_engine(provider).extract(
                images=[ImageInput(data=_test_image(), media_type="image/png")],
                instructions="This is a connection test. Read the text in the picture.",
                schema=TEST_SCHEMA, max_output_tokens=2000,
                text='Answer with {"ok": true, "text": "<the text in the picture>"}.',
            )
        except SecretUnreadable as exc:
            return Response({"ok": False, "code": "provider_auth", "message": str(exc)})
        except EngineError as exc:
            return Response({"ok": False, "code": exc.code, "message": exc.message[:500],
                             "seconds": round(time.monotonic() - started, 1)})
        return Response({"ok": True, "model": result.model, "answer": result.data,
                         "seconds": round(time.monotonic() - started, 1)})


class ProvidersForCountryView(_Admin):
    def get(self, request):
        from ai.router import providers_for

        code = str(request.query_params.get("country") or "").upper()[:2]
        return Response({"country": code, "results": [serialize(p) for p in providers_for(code)]})


urlpatterns = [
    path("admin/providers/", ProvidersView.as_view(), name="providers"),
    path("admin/providers/for-country/", ProvidersForCountryView.as_view(), name="providers-for-country"),
    path("admin/providers/<uuid:provider_id>/", ProviderView.as_view(), name="provider"),
    path("admin/providers/<uuid:provider_id>/test/", ProviderTestView.as_view(), name="provider-test"),
]
