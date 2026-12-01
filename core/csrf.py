"""CSRF failure page (settings.CSRF_FAILURE_VIEW).

Same rejection as Django's (status 403; the middleware has already logged the
reason), but it helps the person instead of a dead end: a stale page or an
old service worker of the site (one cached /admin/login/ for ever) is the
usual cause, so the page refreshes the site's service worker, then offers a
freshly loaded copy of the form.
"""
from __future__ import annotations

from django.http import HttpResponseForbidden
from django.utils.html import escape

PAGE = """<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>403 — CSRF</title>
<style>
  body {{ font-family: system-ui, sans-serif; max-width: 34rem; margin: 3rem auto; padding: 0 1rem; line-height: 1.8; color: #1c1917; }}
  h1 {{ font-size: 1.25rem; }}
  a.button {{ display: inline-block; margin-top: 1rem; padding: .6rem 1.2rem; border-radius: .6rem; background: #c15205; color: #fff; text-decoration: none; }}
  .en {{ direction: ltr; text-align: left; color: #57534e; font-size: .9rem; margin-top: 2rem; }}
</style>
</head>
<body>
<h1>این صفحه قدیمی بود و فرم پذیرفته نشد (403)</h1>
<p>برای امنیت، فرم باید از صفحه‌ای که همین الان باز شده فرستاده شود. صفحه را تازه کنید و دوباره وارد شوید.</p>
<a class="button" href="{retry}">بارگذاری دوباره و تلاش مجدد</a>
<p class="en">The form came from an outdated page, so it was refused (CSRF, 403).
Reload the page and sign in again.</p>
<script>
  // An old service worker of this site may have served a cached copy of the
  // form: make the browser fetch the current one (it replaces the old worker).
  if ('serviceWorker' in navigator) {{
    navigator.serviceWorker.getRegistrations().then(function (regs) {{
      regs.forEach(function (r) {{ r.update(); }});
    }});
  }}
</script>
</body>
</html>"""


def csrf_failure(request, reason=""):
    path = request.get_full_path() if request.method == "GET" else request.path
    # Only same-site relative paths: never echo an absolute or scheme URL back.
    retry = path if path.startswith("/") and not path.startswith("//") else "/admin/login/"
    response = HttpResponseForbidden(PAGE.format(retry=escape(retry)), content_type="text/html; charset=utf-8")
    response["Cache-Control"] = "no-store"
    return response
