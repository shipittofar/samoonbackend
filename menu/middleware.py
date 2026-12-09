"""Make ``?lang=`` the active menu language for public menu reads."""
from __future__ import annotations

from menu.i18n import language_code, use_language


class MenuLanguageMiddleware:
    """For GET requests under /api/menu/ with ``?lang=<menu language>``, the
    menu output serializers return translated names and descriptions. Writes,
    the console and requests without ``lang`` see the owner's own text."""

    PREFIX = "/api/menu/"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method in ("GET", "HEAD") and request.path.startswith(self.PREFIX):
            code = language_code(request.GET.get("lang"))
            if code:
                with use_language(code):
                    return self.get_response(request)
        return self.get_response(request)
