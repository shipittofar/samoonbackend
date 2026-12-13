"""Upload and object-storage settings, edited by platform superusers.

Stored as PlatformSetting(key="storage.settings"). Every part is optional; an
empty value means "use the built-in default" (the server .env for the
connection, uploads/purposes.py for the limits).

Parts:

* ``connection`` — the Arvan (S3-compatible) object storage: ``endpointUrl``,
  ``bucketName``, ``region`` and ``publicBaseUrl`` (an https origin such as a
  CDN that serves the bucket's files; empty = ``{endpointUrl}/{bucket}``).
  The access key and the secret key are never stored here: they stay in the
  server .env (ARVAN_ACCESS_KEY / ARVAN_SECRET_KEY) and the API only says
  whether each one is set.
* ``purposes`` — per upload purpose: ``maxMb``, ``types`` (MIME types; only a
  subset of what the purpose accepts in code, and only for picture purposes)
  and ``maxDimension`` (longest side of the largest saved picture, px).
* ``images`` — ``webpQuality`` of the saved WebP pictures.
* ``reviews`` — ``maxPhotos`` a customer may attach to one review.

Readers (uploads.purposes.get_purpose, uploads.object_store,
uploads.storage.PlatformS3Storage, reviews) call the cached helpers below, so a
save reaches every web and Celery process within a few seconds.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import quote, urlparse, urlsplit, urlunsplit

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from rest_framework.exceptions import ValidationError

from platform_settings.models import PlatformSetting, PlatformSettingChange

logger = logging.getLogger(__name__)

STORAGE_KEY = "storage.settings"
CORS_LOG_KEY = "storage.cors"  # change log only: when the bucket CORS was set
CACHE_KEY = "platform-storage-settings:v1"
CACHE_TTL = 300
# Each process also keeps the value for a moment, so a busy page does not
# ask Redis once per picture.
LOCAL_TTL = 5.0

DEFAULT_REGION = "default"
DEFAULT_ENDPOINT = "https://samoon.s3.ir-thr-at1.arvanstorage.ir"
DEFAULT_WEBP_QUALITY = 80
DEFAULT_REVIEW_MAX_PHOTOS = 4

MAX_MB = 100
MIN_DIMENSION, MAX_DIMENSION = 400, 4000
MIN_QUALITY, MAX_QUALITY = 40, 100
MAX_REVIEW_PHOTOS = 10
MAX_REASON = 500

# Picture types and their file extensions (purposes with require_image).
IMAGE_TYPE_EXTENSIONS = {
    "image/jpeg": ("jpg", "jpeg"),
    "image/png": ("png",),
    "image/webp": ("webp",),
    "image/gif": ("gif",),
}

_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_REGION = re.compile(r"^[a-z0-9-]{1,40}$")

_local: dict = {"at": 0.0, "value": None}


def _err(field: str, message: str):
    raise ValidationError({field: message})


# ---------------------------------------------------------------- reading


def _load() -> dict:
    row = PlatformSetting.objects.filter(key=STORAGE_KEY).values_list("value", flat=True).first()
    return row if isinstance(row, dict) else {}


def get_saved() -> dict:
    """The saved settings ({} until a superuser saves), cached."""
    now = time.monotonic()
    if _local["value"] is not None and now - _local["at"] < LOCAL_TTL:
        return _local["value"]
    value = None
    try:
        value = cache.get(CACHE_KEY)
    except Exception:  # noqa: BLE001 — Redis down: read the database
        value = None
    if not isinstance(value, dict):
        try:
            value = _load()
        except Exception:  # noqa: BLE001 — no database yet (migrate, checks)
            logger.debug("Storage settings unavailable; using defaults", exc_info=True)
            return {}
        try:
            cache.set(CACHE_KEY, value, CACHE_TTL)
        except Exception:  # noqa: BLE001
            pass
    _local.update(at=now, value=value)
    return value


def _forget_local() -> None:
    _local.update(at=0.0, value=None)


def env_connection() -> dict:
    """The connection the server .env gives (no secrets)."""
    return {
        "endpointUrl": (getattr(settings, "AWS_S3_ENDPOINT_URL", None) or "").rstrip("/"),
        "bucketName": getattr(settings, "AWS_STORAGE_BUCKET_NAME", None) or "",
        "region": getattr(settings, "AWS_S3_REGION_NAME", None) or DEFAULT_REGION,
        "publicBaseUrl": (getattr(settings, "UPLOADS_PUBLIC_BASE_URL", None) or "").rstrip("/"),
    }


_ARVAN_HOST_SUFFIXES = (".arvanstorage.ir", ".arvanstorage.com")
_ARVAN_SERVICE_LABELS = ("s3", "hot")


def regional_endpoint(endpoint: str) -> str:
    """Arvan's regional endpoint for an address that may carry a bucket in front.

    The Arvan panel shows a bucket's own address (``https://stsamoon.hot.ir-central1
    .arvanstorage.ir``). Used as the endpoint, the bucket name ends up in the link
    twice (``…/stsamoon/stsamoon/…``) and uploads are refused. The endpoint must be
    the regional one (``https://hot.ir-central1.arvanstorage.ir``), see
    https://www.arvancloud.ir/api/storage/1.0.0 (Regions).
    """
    if not endpoint:
        return endpoint
    parts = urlsplit(endpoint)
    host = (parts.hostname or "").lower()
    if not host.endswith(_ARVAN_HOST_SUFFIXES):
        return endpoint
    labels = host.split(".")
    if len(labels) > 3 and labels[0] not in _ARVAN_SERVICE_LABELS and labels[1] in _ARVAN_SERVICE_LABELS:
        host = ".".join(labels[1:])
        netloc = host if not parts.port else f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, netloc, "", "", "")).rstrip("/")
    return endpoint


def connection() -> dict:
    """The connection in use: saved values over the .env ones."""
    saved = get_saved().get("connection") or {}
    out = env_connection()
    for key in out:
        value = saved.get(key)
        if isinstance(value, str) and value:
            out[key] = value
    out["endpointUrl"] = regional_endpoint(out["endpointUrl"])
    return out


def keys_status() -> dict:
    """Whether the storage keys are set and where from (console or .env). Never a key."""
    from platform_settings.services import storage_secrets

    return storage_secrets.status()


def public_url(key: str) -> str | None:
    """The public link of a stored file when a public base URL is in use."""
    base = connection()["publicBaseUrl"]
    if not base:
        return None
    return f"{base}/{quote(key.lstrip('/'), safe='/')}"


def purpose_overrides(purpose: str) -> dict:
    value = (get_saved().get("purposes") or {}).get(purpose)
    return value if isinstance(value, dict) else {}


def webp_quality() -> int:
    value = (get_saved().get("images") or {}).get("webpQuality")
    return value if isinstance(value, int) else DEFAULT_WEBP_QUALITY


def review_max_photos() -> int:
    value = (get_saved().get("reviews") or {}).get("maxPhotos")
    return value if isinstance(value, int) else DEFAULT_REVIEW_MAX_PHOTOS


# ---------------------------------------------------------------- checking


def _https_origin(raw, field: str) -> str:
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str):
        _err(field, "Must be a link.")
    value = raw.strip().rstrip("/")
    if not value:
        return ""
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
        _err(field, "Enter an https link (no query).")
    if parsed.username or parsed.password:
        _err(field, "Must not contain a user name or password.")
    if len(value) > 300:
        _err(field, "At most 300 characters.")
    return value


def _connection(raw) -> dict:
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        _err("connection", "Must be an object.")
    unknown = set(raw) - {"endpointUrl", "bucketName", "region", "publicBaseUrl"}
    if unknown:
        # Keys and secrets are never accepted here.
        _err("connection", f"Unknown fields: {', '.join(sorted(unknown))}.")
    out = {}
    endpoint = _https_origin(raw.get("endpointUrl"), "connection.endpointUrl")
    if endpoint:
        out["endpointUrl"] = regional_endpoint(endpoint)
    bucket = raw.get("bucketName") or ""
    if not isinstance(bucket, str):
        _err("connection.bucketName", "Must be text.")
    bucket = bucket.strip()
    if bucket:
        if not _BUCKET.match(bucket):
            _err("connection.bucketName", "3–63 lowercase letters, digits, dots or dashes.")
        out["bucketName"] = bucket
    region = raw.get("region") or ""
    if not isinstance(region, str):
        _err("connection.region", "Must be text.")
    region = region.strip()
    if region:
        if not _REGION.match(region):
            _err("connection.region", "Lowercase letters, digits and dashes.")
        out["region"] = region
    public = _https_origin(raw.get("publicBaseUrl"), "connection.publicBaseUrl")
    if public:
        out["publicBaseUrl"] = public
    return out


def _int(raw, field: str, low: int, high: int) -> int | None:
    if raw in (None, ""):
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or int(raw) != raw:
        _err(field, "Must be a whole number.")
    value = int(raw)
    if not low <= value <= high:
        _err(field, f"Must be between {low} and {high}.")
    return value


def _purposes(raw) -> dict:
    from uploads.purposes import BASE_PURPOSE_REGISTRY

    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict):
        _err("purposes", "Must be an object.")
    out = {}
    for purpose, rules in raw.items():
        base = BASE_PURPOSE_REGISTRY.get(purpose)
        if base is None:
            _err("purposes", f"Unknown upload purpose: {purpose}.")
        if rules in (None, ""):
            continue
        if not isinstance(rules, dict):
            _err(f"purposes.{purpose}", "Must be an object.")
        unknown = set(rules) - {"maxMb", "types", "maxDimension"}
        if unknown:
            _err(f"purposes.{purpose}", f"Unknown fields: {', '.join(sorted(unknown))}.")
        cleaned = {}
        max_mb = _int(rules.get("maxMb"), f"purposes.{purpose}.maxMb", 1, MAX_MB)
        if max_mb is not None:
            cleaned["maxMb"] = max_mb
        types = rules.get("types")
        if types not in (None, ""):
            if not base.require_image:
                _err(f"purposes.{purpose}.types", "File types of this purpose cannot be changed.")
            if not isinstance(types, list) or not types or not all(isinstance(t, str) for t in types):
                _err(f"purposes.{purpose}.types", "Choose at least one file type.")
            allowed = set(base.allowed_mime_types)
            if not set(types) <= allowed:
                _err(f"purposes.{purpose}.types", f"Allowed: {', '.join(sorted(allowed))}.")
            cleaned["types"] = sorted(set(types))
        if "maxDimension" in rules and rules["maxDimension"] not in (None, ""):
            if not base.require_image:
                _err(f"purposes.{purpose}.maxDimension", "This purpose has no pictures.")
            cleaned["maxDimension"] = _int(
                rules["maxDimension"], f"purposes.{purpose}.maxDimension", MIN_DIMENSION, MAX_DIMENSION
            )
        if cleaned:
            out[purpose] = cleaned
    return out


def normalize(raw) -> dict:
    if not isinstance(raw, dict):
        _err("settings", "Expected a JSON object.")
    out = {}
    conn = _connection(raw.get("connection"))
    if conn:
        out["connection"] = conn
    purposes = _purposes(raw.get("purposes"))
    if purposes:
        out["purposes"] = purposes
    images = raw.get("images") or {}
    if not isinstance(images, dict):
        _err("images", "Must be an object.")
    quality = _int(images.get("webpQuality"), "images.webpQuality", MIN_QUALITY, MAX_QUALITY)
    if quality is not None:
        out["images"] = {"webpQuality": quality}
    reviews = raw.get("reviews") or {}
    if not isinstance(reviews, dict):
        _err("reviews", "Must be an object.")
    photos = _int(reviews.get("maxPhotos"), "reviews.maxPhotos", 0, MAX_REVIEW_PHOTOS)
    if photos is not None:
        out["reviews"] = {"maxPhotos": photos}
    return out


# ---------------------------------------------------------------- connection test


def check_connection(conn: dict, keys: tuple[str, str] | None = None) -> dict:
    """Try the bucket with ``keys`` (default: the keys in use, console or .env).
    {"ok": bool, "code": str, "message": str}. Never includes a key in the answer.
    """
    from platform_settings.services import storage_secrets

    access, secret = keys or storage_secrets.credentials()
    if not (access and secret):
        return {"ok": False, "code": "keys_missing", "message": "The storage keys are not set."}
    if not conn.get("bucketName"):
        return {"ok": False, "code": "bucket_missing", "message": "No bucket name."}
    from botocore.exceptions import BotoCoreError, ClientError

    try:
        client = _bucket_client(conn, (access, secret))
        client.head_bucket(Bucket=conn["bucketName"])
    except ClientError as exc:
        code = str((exc.response.get("Error") or {}).get("Code") or "error")
        messages = {
            "404": "The bucket was not found at this endpoint.",
            "NoSuchBucket": "The bucket was not found at this endpoint.",
            "403": "The keys cannot open this bucket.",
            "AccessDenied": "The keys cannot open this bucket.",
            "InvalidAccessKeyId": "The access key is not valid.",
            "SignatureDoesNotMatch": "The secret key does not match the access key.",
        }
        return {"ok": False, "code": code, "message": messages.get(code, "The storage refused the request.")}
    except (BotoCoreError, ValueError) as exc:
        logger.info("Storage connection test failed: %s", type(exc).__name__)
        return {"ok": False, "code": "unreachable", "message": "The endpoint could not be reached."}
    return {"ok": True, "code": "ok", "message": "", "cors": cors_status(conn, client=client)}


def _bucket_client(conn: dict, keys: tuple[str, str]):
    """An S3 client for bucket calls on Arvan's regional endpoint (path style)."""
    import boto3
    from botocore.config import Config as BotoConfig

    access, secret = keys
    return boto3.client(
        "s3",
        endpoint_url=regional_endpoint(conn.get("endpointUrl") or "") or None,
        aws_access_key_id=access,
        aws_secret_access_key=secret,
        region_name=conn.get("region") or DEFAULT_REGION,
        config=BotoConfig(
            signature_version="s3v4",
            connect_timeout=5,
            read_timeout=10,
            retries={"max_attempts": 1},
            s3={"addressing_style": "path"},
        ),
    )


# ------------------------------------------------------------------ CORS
#
# Pictures go from the browser straight to the bucket (presigned PUT). The
# browser first asks the bucket whether the website may do that; the answer is
# the bucket's CORS rules. A new bucket has none, so every upload fails with a
# 403 until they are set. The website's addresses come from the server's own
# settings (CORS_ALLOWED_ORIGINS and PUBLIC_SITE_URL).

CORS_METHODS = ["GET", "PUT", "POST", "DELETE", "HEAD"]
CORS_EXPOSE = ["ETag", "Content-Type", "Content-Length", "x-amz-request-id"]
_DEV_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000")


def site_origins() -> list[str]:
    """The website addresses that upload to the bucket."""
    out: list[str] = []
    candidates = list(getattr(settings, "CORS_ALLOWED_ORIGINS", []) or [])
    site = (getattr(settings, "PUBLIC_SITE_URL", "") or "").strip()
    if site:
        parts = urlsplit(site)
        if parts.scheme and parts.netloc:
            candidates.append(f"{parts.scheme}://{parts.netloc}")
    candidates.extend(_DEV_ORIGINS)
    for origin in candidates:
        origin = (origin or "").strip().rstrip("/")
        if origin and origin not in out:
            out.append(origin)
    return out


def _cors_rule() -> dict:
    return {
        "AllowedOrigins": site_origins(),
        "AllowedMethods": list(CORS_METHODS),
        "AllowedHeaders": ["*"],
        "ExposeHeaders": list(CORS_EXPOSE),
        "MaxAgeSeconds": 3600,
    }


def _site_origins_to_check() -> list[str]:
    return [o for o in site_origins() if o not in _DEV_ORIGINS]


def _missing_origins(rules: list[dict]) -> list[str]:
    missing = []
    for origin in _site_origins_to_check():
        covered = False
        for rule in rules or []:
            origins = rule.get("AllowedOrigins") or []
            methods = {m.upper() for m in rule.get("AllowedMethods") or []}
            if (origin in origins or "*" in origins) and {"PUT", "GET"} <= methods:
                covered = True
                break
        if not covered:
            missing.append(origin)
    return missing


def cors_status(conn: dict | None = None, keys: tuple[str, str] | None = None, *, client=None) -> dict:
    """Whether the bucket lets the website upload.

    {"state": "ok" | "missing" | "incomplete" | "unknown", "missingOrigins": [...],
    "origins": [...]}. "missing": no rules at all; "incomplete": rules that leave
    out some website address; "unknown": the rules could not be read.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    conn = conn or connection()
    out = {"state": "unknown", "missingOrigins": [], "origins": _site_origins_to_check()}
    try:
        if client is None:
            from platform_settings.services import storage_secrets

            access, secret = keys or storage_secrets.credentials()
            if not (access and secret and conn.get("bucketName")):
                return out
            client = _bucket_client(conn, (access, secret))
        rules = client.get_bucket_cors(Bucket=conn["bucketName"]).get("CORSRules") or []
    except ClientError as exc:
        code = str((exc.response.get("Error") or {}).get("Code") or "")
        if code == "NoSuchCORSConfiguration":
            out.update(state="missing", missingOrigins=out["origins"])
        return out
    except (BotoCoreError, ValueError):
        return out
    missing = _missing_origins(rules)
    out.update(state="incomplete" if missing else "ok", missingOrigins=missing)
    return out


def apply_cors(*, user=None, conn: dict | None = None, keys: tuple[str, str] | None = None) -> dict:
    """Set the bucket's CORS so the website can upload. Rules already on the
    bucket are kept; the website's rule is added (or replaced).

    {"ok": bool, "code": str, "message": str, "cors": cors_status}.
    """
    from botocore.exceptions import BotoCoreError, ClientError

    from platform_settings.services import storage_secrets

    conn = conn or connection()
    access, secret = keys or storage_secrets.credentials()
    if not (access and secret):
        return {"ok": False, "code": "keys_missing", "message": "The storage keys are not set."}
    if not conn.get("bucketName"):
        return {"ok": False, "code": "bucket_missing", "message": "No bucket name."}
    ours = _cors_rule()
    try:
        client = _bucket_client(conn, (access, secret))
        try:
            existing = client.get_bucket_cors(Bucket=conn["bucketName"]).get("CORSRules") or []
        except ClientError as exc:
            if str((exc.response.get("Error") or {}).get("Code") or "") != "NoSuchCORSConfiguration":
                raise
            existing = []
        # Drop an earlier copy of our rule (same methods, origins a subset of ours).
        kept = [
            r for r in existing
            if not (
                sorted(m.upper() for m in r.get("AllowedMethods") or []) == sorted(CORS_METHODS)
                and set(r.get("AllowedOrigins") or []) <= set(ours["AllowedOrigins"])
            )
        ]
        kept = [{k: v for k, v in r.items() if k != "ID" or v} for r in kept]
        client.put_bucket_cors(Bucket=conn["bucketName"], CORSConfiguration={"CORSRules": [*kept, ours]})
        status = cors_status(conn, client=client)
    except ClientError as exc:
        code = str((exc.response.get("Error") or {}).get("Code") or "error")
        logger.info("Setting bucket CORS failed: %s", code)
        messages = {
            "403": "The keys may not change this bucket's CORS.",
            "AccessDenied": "The keys may not change this bucket's CORS.",
            "404": "The bucket was not found at this endpoint.",
            "NoSuchBucket": "The bucket was not found at this endpoint.",
        }
        return {"ok": False, "code": code, "message": messages.get(code, "The storage refused the request.")}
    except (BotoCoreError, ValueError) as exc:
        logger.info("Setting bucket CORS failed: %s", type(exc).__name__)
        return {"ok": False, "code": "unreachable", "message": "The endpoint could not be reached."}
    PlatformSettingChange.objects.create(
        key=CORS_LOG_KEY,
        previous_value=None,
        new_value={"bucket": conn["bucketName"], "origins": ours["AllowedOrigins"]},
        reason="",
        changed_by=user if getattr(user, "is_authenticated", False) else None,
    )
    return {"ok": True, "code": "ok", "message": "", "cors": status}


def ensure_cors(*, user=None, conn: dict | None = None, keys: tuple[str, str] | None = None) -> dict:
    """After the connection or keys change: set the bucket's CORS when it does
    not already let the website upload. Never raises."""
    try:
        status = cors_status(conn, keys)
        if status["state"] == "ok":
            return {"ok": True, "code": "already", "message": "", "cors": status}
        if status["state"] == "unknown":
            return {"ok": False, "code": "unknown", "message": "The bucket's CORS could not be read.", "cors": status}
        return apply_cors(user=user, conn=conn, keys=keys)
    except Exception:  # noqa: BLE001 - saving the settings must not fail because of this
        logger.exception("Could not set the bucket's CORS")
        return {"ok": False, "code": "error", "message": "The bucket's CORS could not be set."}


# ---------------------------------------------------------------- saving


def _effective_with(saved_connection: dict) -> dict:
    out = env_connection()
    out.update({k: v for k, v in saved_connection.items() if v})
    return out


@transaction.atomic
def effective_connection(saved_connection: dict) -> dict:
    """The connection that ``saved_connection`` gives with the .env values."""
    out = _effective_with(saved_connection)
    out["endpointUrl"] = regional_endpoint(out["endpointUrl"])
    return out


def save(*, user, data) -> dict:
    """Replace the settings. When the bucket, endpoint or region change, the new
    connection must pass check_connection unless ``force`` is true (a wrong
    bucket hides every picture on the site)."""
    if not isinstance(data, dict):
        _err("settings", "Expected a JSON object.")
    reason = data.get("reason") or ""
    if not isinstance(reason, str) or len(reason) > MAX_REASON:
        _err("reason", f"At most {MAX_REASON} characters.")
    value = normalize(data.get("settings") if "settings" in data else data)

    row = PlatformSetting.objects.select_for_update().filter(key=STORAGE_KEY).first()
    previous = row.value if row else {}
    before = _effective_with((previous or {}).get("connection") or {})
    after = _effective_with(value.get("connection") or {})
    moved = any(before[k] != after[k] for k in ("endpointUrl", "bucketName", "region"))
    if moved and data.get("force") is not True:
        result = check_connection(after)
        if not result["ok"]:
            raise ValidationError({"connection": result["message"], "code": result["code"]})

    if row is None:
        row = PlatformSetting(key=STORAGE_KEY)
    row.value = value
    row.updated_by = user if getattr(user, "is_authenticated", False) else None
    row.save()
    PlatformSettingChange.objects.create(
        key=STORAGE_KEY,
        previous_value=previous or None,
        new_value=value,
        reason=reason.strip(),
        changed_by=row.updated_by,
    )
    transaction.on_commit(_refresh_cache)
    return value


def reset(*, user) -> None:
    row = PlatformSetting.objects.filter(key=STORAGE_KEY).first()
    if row is None:
        return
    PlatformSettingChange.objects.create(
        key=STORAGE_KEY,
        previous_value=row.value,
        new_value=None,
        reason="",
        changed_by=user if getattr(user, "is_authenticated", False) else None,
    )
    row.delete()
    transaction.on_commit(_refresh_cache)


def _refresh_cache() -> None:
    try:
        cache.set(CACHE_KEY, _load(), CACHE_TTL)
    except Exception:  # noqa: BLE001
        pass
    _forget_local()


# ---------------------------------------------------------------- views


def policies() -> dict:
    """The upload rules in use, per purpose (public: the browser checks a file
    before sending it; the server checks it again)."""
    from uploads.purposes import BASE_PURPOSE_REGISTRY, get_purpose

    out = {}
    for name in BASE_PURPOSE_REGISTRY:
        policy = get_purpose(name)
        out[name] = {
            "maxBytes": policy.max_bytes,
            "allowedMimeTypes": sorted(policy.allowed_mime_types),
            "allowedExtensions": sorted(policy.allowed_extensions),
            "maxDimension": policy.max_dimension,
        }
    return {"purposes": out, "reviewMaxPhotos": review_max_photos(), "mediaBaseUrl": media_base_url()}


def media_base_url() -> str:
    """Where a stored file's key is served from, as the storage builds links
    (the public base URL, else the bucket on the endpoint in use). The website
    joins bare keys to this, so it follows the console instead of a fixed host."""
    base = connection()["publicBaseUrl"]
    if base:
        return base
    try:
        from django.core.files.storage import default_storage

        probe = "probe"
        link = default_storage.url(probe)
    except Exception:  # noqa: BLE001 - no usable connection yet
        return ""
    return link[: -len(probe)].rstrip("/") if link.endswith(probe) else ""


def admin_view() -> dict:
    """Everything the superuser page needs (no secrets)."""
    from uploads.purposes import BASE_PURPOSE_REGISTRY

    row = PlatformSetting.objects.filter(key=STORAGE_KEY).first()
    defaults = {
        name: {
            "maxMb": round(p.max_bytes / (1024 * 1024), 2),
            "types": sorted(p.allowed_mime_types),
            "maxDimension": p.max_dimension,
            "image": p.require_image,
            "public": p.public_object,
        }
        for name, p in BASE_PURPOSE_REGISTRY.items()
    }
    return {
        "settings": (row.value if row else {}) or {},
        "updatedAt": row.updated_at.isoformat() if row else None,
        "connection": connection(),
        "envConnection": env_connection(),
        "keys": keys_status(),
        "siteOrigins": _site_origins_to_check(),
        "uploadsDirect": bool(getattr(settings, "UPLOADS_DIRECT", True)),
        "defaults": {
            "purposes": defaults,
            "webpQuality": DEFAULT_WEBP_QUALITY,
            "reviewMaxPhotos": DEFAULT_REVIEW_MAX_PHOTOS,
        },
        "limits": {
            "maxMb": MAX_MB,
            "dimension": [MIN_DIMENSION, MAX_DIMENSION],
            "quality": [MIN_QUALITY, MAX_QUALITY],
            "reviewPhotos": MAX_REVIEW_PHOTOS,
        },
    }
