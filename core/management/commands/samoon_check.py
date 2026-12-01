"""Check the security settings Django is actually running with.

    manage.py samoon_check --domain kadover.ir

Run inside the web container (deploy/verify.sh does). Prints PASS/FAIL per
check and exits non-zero if any fails. Never prints secret values.
"""
from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import RequestFactory

EXPECTED_PROXY_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
CSRF_MIDDLEWARE = "django.middleware.csrf.CsrfViewMiddleware"


def run_checks(domain: str | None) -> list[tuple[bool, str]]:
    s = settings
    results: list[tuple[bool, str]] = []

    def check(ok: bool, label: str):
        results.append((bool(ok), label))

    check(not s.DEBUG, "DEBUG is False")
    check(bool(s.SECRET_KEY) and not s.SECRET_KEY.startswith("django-insecure"), "SECRET_KEY is set (not the dev key)")
    check(CSRF_MIDDLEWARE in s.MIDDLEWARE, "CsrfViewMiddleware is enabled")
    check(s.CSRF_COOKIE_SECURE is True, "CSRF_COOKIE_SECURE is True")
    check(s.SESSION_COOKIE_SECURE is True, "SESSION_COOKIE_SECURE is True")
    check(s.CSRF_COOKIE_HTTPONLY is False, "CSRF cookie readable by the frontend (CSRF_COOKIE_HTTPONLY False)")
    check(s.CSRF_COOKIE_SAMESITE == "Lax", f"CSRF_COOKIE_SAMESITE is Lax ({s.CSRF_COOKIE_SAMESITE!r})")
    check(getattr(s, "CSRF_USE_SESSIONS", False) is False, "CSRF token kept in the csrftoken cookie (CSRF_USE_SESSIONS False)")
    check(s.CSRF_COOKIE_DOMAIN is None, "CSRF_COOKIE_DOMAIN not set (host-only cookie)")
    check(tuple(s.SECURE_PROXY_SSL_HEADER or ()) == EXPECTED_PROXY_HEADER,
          f"SECURE_PROXY_SSL_HEADER is {EXPECTED_PROXY_HEADER}")

    host = domain or (s.ALLOWED_HOSTS[0] if s.ALLOWED_HOSTS else "localhost")
    if domain:
        check(domain in s.ALLOWED_HOSTS, f"ALLOWED_HOSTS contains {domain}")
        check(f"https://{domain}" in s.CSRF_TRUSTED_ORIGINS, f"CSRF_TRUSTED_ORIGINS contains https://{domain}")
        insecure = [o for o in s.CSRF_TRUSTED_ORIGINS if o.startswith("http://") and domain in o]
        check(not insecure, f"no plain-http origin for {domain} is trusted")

    factory = RequestFactory()
    via_https = factory.get("/admin/login/", HTTP_HOST=host, HTTP_X_FORWARDED_PROTO="https")
    check(via_https.is_secure(), "request.is_secure() is True for a request nginx marks as HTTPS")
    via_http = factory.get("/admin/login/", HTTP_HOST=host, HTTP_X_FORWARDED_PROTO="http")
    check(not via_http.is_secure(), "request.is_secure() is False for a request nginx marks as HTTP")
    return results


class Command(BaseCommand):
    help = "Check the effective HTTPS / cookie / CSRF settings (exits 1 on any failure)."

    def add_arguments(self, parser):
        parser.add_argument("--domain", default="", help="The public domain the site is served on.")

    def handle(self, *args, **options):
        domain = (options["domain"] or "").strip().lower() or None
        results = run_checks(domain)
        for ok, label in results:
            self.stdout.write(f"{'PASS' if ok else 'FAIL'}  {label}")
        failed = [label for ok, label in results if not ok]
        if failed:
            raise CommandError(f"{len(failed)} check(s) failed")
        self.stdout.write(self.style.SUCCESS(f"All {len(results)} Django security checks passed"))
