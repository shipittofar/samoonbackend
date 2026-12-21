"""The request's language (Accept-Language / ?lang=) for place names in responses."""
from __future__ import annotations

from contextvars import ContextVar

_language: ContextVar[str] = ContextVar("geo_language", default="fa")


def current_language() -> str:
    return _language.get()


class PlaceLanguageMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        raw = request.GET.get("lang") or request.headers.get("Accept-Language", "") or "fa"
        token = _language.set(raw.split(",")[0].split(";")[0].split("-")[0].strip().lower() or "fa")
        try:
            return self.get_response(request)
        finally:
            _language.reset(token)
