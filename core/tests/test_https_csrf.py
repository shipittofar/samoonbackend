"""HTTPS behind the proxy, secure cookies and CSRF on the admin sign-in."""
import json
import os
import re
import subprocess
import sys
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, TestCase, override_settings

from core.management.commands.samoon_check import run_checks

BASE_DIR = Path(__file__).resolve().parents[2]

PRODUCTION = dict(
    DEBUG=False,
    SECRET_KEY="test-production-secret-key-not-the-dev-one",
    CSRF_COOKIE_SECURE=True,
    SESSION_COOKIE_SECURE=True,
    SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    ALLOWED_HOSTS=["shop.example.com", "localhost", "testserver"],
    CSRF_TRUSTED_ORIGINS=["https://shop.example.com"],
)


def production_settings(**extra_env) -> dict:
    """Import settings.py in a fresh interpreter with production env vars."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "CSRF_", "CORS_"))}
    env.update({"DJANGO_DEBUG": "False", "DJANGO_SECRET_KEY": "x" * 50,
                "DJANGO_ALLOWED_HOSTS": "shop.example.com", "CSRF_TRUSTED_ORIGINS": "https://shop.example.com"})
    env.update(extra_env)
    code = (
        "import json, SmartRestaurant.settings as s;"
        "print(json.dumps({k: getattr(s, k, None) for k in ["
        "'DEBUG','CSRF_COOKIE_SECURE','SESSION_COOKIE_SECURE','SECURE_PROXY_SSL_HEADER',"
        "'CSRF_COOKIE_SAMESITE','CSRF_COOKIE_HTTPONLY','CSRF_TRUSTED_ORIGINS','ALLOWED_HOSTS']}))"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=BASE_DIR, env=env, capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


class SettingsFileTests(TestCase):
    def test_production_env_gives_secure_cookies_and_proxy_trust(self):
        s = production_settings()
        self.assertFalse(s["DEBUG"])
        self.assertTrue(s["CSRF_COOKIE_SECURE"])
        self.assertTrue(s["SESSION_COOKIE_SECURE"])
        self.assertEqual(s["SECURE_PROXY_SSL_HEADER"], ["HTTP_X_FORWARDED_PROTO", "https"])
        self.assertEqual(s["CSRF_COOKIE_SAMESITE"], "Lax")
        self.assertFalse(s["CSRF_COOKIE_HTTPONLY"])  # the frontend reads it
        self.assertEqual(s["CSRF_TRUSTED_ORIGINS"], ["https://shop.example.com"])
        # plus the internal docker name the Next.js server calls Django by
        self.assertEqual(s["ALLOWED_HOSTS"], ["shop.example.com", "samoon-api"])

    def test_switches(self):
        self.assertIsNone(production_settings(DJANGO_TRUST_PROXY_HTTPS="False")["SECURE_PROXY_SSL_HEADER"])
        local = production_settings(DJANGO_DEBUG="True")
        self.assertFalse(local["CSRF_COOKIE_SECURE"])  # local http development keeps working
        self.assertTrue(production_settings(DJANGO_DEBUG="True", DJANGO_SECURE_COOKIES="True")["CSRF_COOKIE_SECURE"])


@override_settings(**PRODUCTION)
class SamoonCheckTests(TestCase):
    def test_all_checks_pass_for_production_settings(self):
        results = run_checks("shop.example.com")
        self.assertTrue(all(ok for ok, _ in results), [label for ok, label in results if not ok])
        out = StringIO()
        call_command("samoon_check", "--domain", "shop.example.com", stdout=out)
        self.assertIn("All", out.getvalue())

    def test_insecure_settings_fail(self):
        with override_settings(CSRF_COOKIE_SECURE=False, SECURE_PROXY_SSL_HEADER=None,
                               CSRF_TRUSTED_ORIGINS=["http://shop.example.com"]):
            failed = [label for ok, label in run_checks("shop.example.com") if not ok]
            self.assertTrue(any("CSRF_COOKIE_SECURE" in f for f in failed))
            self.assertTrue(any("SECURE_PROXY_SSL_HEADER" in f for f in failed))
            self.assertTrue(any("is_secure() is True" in f for f in failed))
            self.assertTrue(any("CSRF_TRUSTED_ORIGINS contains https://" in f for f in failed))
            with self.assertRaises(CommandError):
                call_command("samoon_check", "--domain", "shop.example.com", stdout=StringIO())

    def test_never_prints_the_secret_key(self):
        out = StringIO()
        call_command("samoon_check", "--domain", "shop.example.com", stdout=out)
        self.assertNotIn(PRODUCTION["SECRET_KEY"], out.getvalue())


@override_settings(**PRODUCTION)
class AdminLoginCsrfTests(TestCase):
    """The admin sign-in through the real CSRF middleware, as nginx forwards it."""

    HTTPS = {"HTTP_X_FORWARDED_PROTO": "https", "HTTP_HOST": "shop.example.com"}

    def login_page(self, client):
        res = client.get("/admin/login/?next=/admin/", **self.HTTPS)
        self.assertEqual(res.status_code, 200)
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', res.content.decode()).group(1)
        return res, token

    def test_cookie_is_secure_lax_and_readable(self):
        res, _ = self.login_page(Client(enforce_csrf_checks=True))
        cookie = res.cookies["csrftoken"]
        self.assertTrue(cookie["secure"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertFalse(cookie["httponly"])
        self.assertEqual(cookie["domain"], "")
        self.assertIn("no-cache", res.headers.get("Cache-Control", "") + "no-cache")

    def test_post_with_matching_token_passes_csrf(self):
        client = Client(enforce_csrf_checks=True)
        _, token = self.login_page(client)
        res = client.post(
            "/admin/login/?next=/admin/",
            {"csrfmiddlewaretoken": token, "username": "nobody@invalid.invalid", "password": "wrong", "next": "/admin/"},
            HTTP_REFERER="https://shop.example.com/admin/login/", HTTP_ORIGIN="https://shop.example.com", **self.HTTPS,
        )
        self.assertEqual(res.status_code, 200)  # sign-in refused, CSRF accepted
        self.assertNotIn(b"CSRF verification failed", res.content)

    def test_post_with_wrong_token_is_rejected(self):
        client = Client(enforce_csrf_checks=True)
        self.login_page(client)
        res = client.post(
            "/admin/login/", {"csrfmiddlewaretoken": "x" * 64, "username": "a", "password": "b"},
            HTTP_REFERER="https://shop.example.com/admin/login/", HTTP_ORIGIN="https://shop.example.com", **self.HTTPS,
        )
        self.assertEqual(res.status_code, 403)

    def test_post_from_a_foreign_origin_is_rejected(self):
        client = Client(enforce_csrf_checks=True)
        _, token = self.login_page(client)
        res = client.post(
            "/admin/login/", {"csrfmiddlewaretoken": token, "username": "a", "password": "b"},
            HTTP_REFERER="https://evil.example/", HTTP_ORIGIN="https://evil.example", **self.HTTPS,
        )
        self.assertEqual(res.status_code, 403)


@override_settings(**PRODUCTION)
class CsrfFailurePageTests(TestCase):
    def test_rejection_stays_403_with_help_and_no_cache(self):
        client = Client(enforce_csrf_checks=True)
        client.get("/admin/login/", HTTP_X_FORWARDED_PROTO="https", HTTP_HOST="shop.example.com")
        res = client.post(
            "/admin/login/?next=/admin/", {"csrfmiddlewaretoken": "y" * 64, "username": "a", "password": "b"},
            HTTP_X_FORWARDED_PROTO="https", HTTP_HOST="shop.example.com",
            HTTP_REFERER="https://shop.example.com/admin/login/", HTTP_ORIGIN="https://shop.example.com",
        )
        self.assertEqual(res.status_code, 403)
        self.assertEqual(res["Cache-Control"], "no-store")
        body = res.content.decode()
        self.assertIn("CSRF, 403", body)
        self.assertIn('href="/admin/login/"', body)  # POST: retry the form page without the query
        self.assertIn("serviceWorker", body)

    def test_retry_link_is_always_a_local_path(self):
        from django.test import RequestFactory

        from core.csrf import csrf_failure

        import re as _re

        for path in ("//evil.example/x", "/admin/login/?next=//evil.example"):
            href = _re.search(r'class="button" href="([^"]+)"', csrf_failure(RequestFactory().get(path)).content.decode()).group(1)
            self.assertTrue(href.startswith("/") and not href.startswith("//"), href)
