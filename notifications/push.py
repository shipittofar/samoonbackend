"""Push notifications through Firebase Cloud Messaging (HTTP v1 API).

Configure on the server (``.env``), never in code or chat:

    FCM_SERVICE_ACCOUNT_FILE=/run/secrets/firebase.json   # path to the key file
    # or FCM_SERVICE_ACCOUNT_JSON='{"type": "service_account", ...}'

Without either, pushes are skipped (everything else keeps working).

Messages are data-only ({title, body, url, ...}); the site's service worker
(public/sw.js) shows them. Tokens Firebase reports as gone are deleted.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from django.core.cache import cache

logger = logging.getLogger(__name__)

TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
SEND_URL = "https://fcm.googleapis.com/v1/projects/{project}/messages:send"
TIMEOUT = 10
ACCESS_TOKEN_CACHE_KEY = "fcm:access-token"


class PushNotConfigured(Exception):
    pass


def _service_account() -> dict | None:
    raw = os.getenv("FCM_SERVICE_ACCOUNT_JSON", "").strip()
    path = os.getenv("FCM_SERVICE_ACCOUNT_FILE", "").strip()
    try:
        if raw:
            info = json.loads(raw)
        elif path:
            with open(path, encoding="utf8") as fh:
                info = json.load(fh)
        else:
            return None
    except (OSError, ValueError):
        logger.error("FCM service account could not be read (check FCM_SERVICE_ACCOUNT_FILE / _JSON)")
        return None
    if not all(info.get(k) for k in ("client_email", "private_key", "project_id")):
        logger.error("FCM service account is missing client_email, private_key or project_id")
        return None
    return info


def is_configured() -> bool:
    return _service_account() is not None


def _post_json(url: str, payload: dict, headers: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json", **headers}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310 — fixed Google URLs
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read() or b"{}")
        except ValueError:
            body = {}
        return exc.code, body


def _access_token(info: dict) -> str:
    cached = cache.get(ACCESS_TOKEN_CACHE_KEY)
    if cached:
        return cached
    import jwt  # PyJWT (installed with djangorestframework-simplejwt)

    now = int(time.time())
    assertion = jwt.encode(
        {"iss": info["client_email"], "scope": SCOPE, "aud": TOKEN_URL, "iat": now, "exp": now + 3600},
        info["private_key"],
        algorithm="RS256",
    )
    form = urllib.parse.urlencode(
        {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion}
    ).encode()
    req = urllib.request.Request(TOKEN_URL, data=form, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310
        data = json.loads(resp.read())
    token = data["access_token"]
    cache.set(ACCESS_TOKEN_CACHE_KEY, token, max(60, int(data.get("expires_in", 3600)) - 600))
    return token


def _is_dead_token(status: int, body: dict) -> bool:
    error = body.get("error") or {}
    codes = {d.get("errorCode") for d in error.get("details") or [] if isinstance(d, dict)}
    return status == 404 or "UNREGISTERED" in codes or (
        status == 400 and "INVALID_ARGUMENT" in codes and "token" in str(error.get("message", "")).lower()
    )


def send_to_device(device, *, title: str, body: str, url: str = "", data: dict | None = None, urgent: bool = False) -> bool:
    """Send one push. True when Firebase accepted it. Deletes dead tokens."""
    info = _service_account()
    if info is None:
        raise PushNotConfigured()
    message = {
        "token": device.token,
        "data": {k: str(v) for k, v in {**(data or {}), "title": title, "body": body, "url": url}.items()},
        "webpush": {"headers": {"Urgency": "high" if urgent else "normal", "TTL": "86400"}},
        "android": {"priority": "high" if urgent else "normal"},
    }
    try:
        status, response = _post_json(
            SEND_URL.format(project=info["project_id"]),
            {"message": message},
            {"Authorization": f"Bearer {_access_token(info)}"},
        )
    except (urllib.error.URLError, TimeoutError, OSError, KeyError, ValueError) as exc:
        logger.warning("FCM send failed for device %s: %s", device.pk, exc)
        raise
    if 200 <= status < 300:
        return True
    if status == 401:
        cache.delete(ACCESS_TOKEN_CACHE_KEY)  # expired early; next try gets a new one
    if _is_dead_token(status, response):
        logger.info("FCM token of device %s is no longer valid; removed", device.pk)
        device.delete()
        return False
    logger.warning("FCM refused a push (status %s): %s", status, (response.get("error") or {}).get("message"))
    if status >= 500 or status in (401, 429):
        raise RuntimeError(f"FCM temporary error {status}")
    return False

