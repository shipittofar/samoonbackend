"""Object-storage keys entered by platform superusers in the console.

Stored encrypted (Fernet) as PlatformSetting(key="storage.secrets"):
``{"accessKey": <token>, "secretKey": <token>, "accessKeyHint": "A1B2"}``.
The encryption key is ``STORAGE_SECRETS_KEY`` from the server .env when set,
otherwise one derived from Django's SECRET_KEY, so a database backup alone
never reveals the keys. If the stored keys cannot be read (e.g. SECRET_KEY
changed), the .env keys are used and the console says so.

Keys are write-only: no API ever returns them, only whether they are set,
where they come from, and the last four characters of the access key. The
change log records that keys changed, never the keys.

When no keys are saved here, ARVAN_ACCESS_KEY / ARVAN_SECRET_KEY from the
server .env are used, as before.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import time

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from rest_framework.exceptions import ValidationError

from platform_settings.models import PlatformSetting, PlatformSettingChange

logger = logging.getLogger(__name__)

SECRETS_KEY = "storage.secrets"
CACHE_KEY = "platform-storage-secrets:v1"
CACHE_TTL = 300
LOCAL_TTL = 5.0
MIN_LEN, MAX_LEN = 8, 256

_local: dict = {"at": 0.0, "value": None}
# Decrypted keys for the stored tokens, so each file access does not decrypt.
_plain: dict = {"tokens": None, "keys": None}


def _fernet() -> Fernet:
    configured = (getattr(settings, "STORAGE_SECRETS_KEY", "") or "").strip()
    if configured:
        try:
            return Fernet(configured.encode())
        except (ValueError, TypeError):
            logger.error("STORAGE_SECRETS_KEY is not a valid Fernet key; using one derived from SECRET_KEY")
    digest = hashlib.sha256(f"samoon-storage-secrets:{settings.SECRET_KEY}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def _decrypt(token: str) -> str | None:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (InvalidToken, ValueError, TypeError):
        return None


def _load() -> dict:
    row = PlatformSetting.objects.filter(key=SECRETS_KEY).values_list("value", flat=True).first()
    return row if isinstance(row, dict) else {}


def _stored() -> dict:
    """The encrypted record ({} when none), cached like the other settings."""
    now = time.monotonic()
    if _local["value"] is not None and now - _local["at"] < LOCAL_TTL:
        return _local["value"]
    value = None
    try:
        value = cache.get(CACHE_KEY)
    except Exception:  # noqa: BLE001
        value = None
    if not isinstance(value, dict):
        try:
            value = _load()
        except Exception:  # noqa: BLE001 — no database yet
            return {}
        try:
            cache.set(CACHE_KEY, value, CACHE_TTL)
        except Exception:  # noqa: BLE001
            pass
    _local.update(at=now, value=value)
    return value


def forget_local() -> None:
    _local.update(at=0.0, value=None)
    _plain.update(tokens=None, keys=None)


def _panel_keys() -> tuple[str, str] | None:
    record = _stored()
    if not record.get("accessKey") or not record.get("secretKey"):
        return None
    tokens = (record["accessKey"], record["secretKey"])
    if _plain["tokens"] == tokens:
        return _plain["keys"]
    access = _decrypt(tokens[0])
    secret = _decrypt(tokens[1])
    keys = (access, secret) if access and secret else None
    _plain.update(tokens=tokens, keys=keys)
    return keys


def credentials() -> tuple[str, str]:
    """(access key, secret key) in use: the console's, else the .env ones ("" when unset)."""
    panel = _panel_keys()
    if panel:
        return panel
    return (
        getattr(settings, "AWS_ACCESS_KEY_ID", None) or "",
        getattr(settings, "AWS_SECRET_ACCESS_KEY", None) or "",
    )


def fingerprint() -> str:
    """A short hash of the keys in use, to notice when they change (never the keys)."""
    access, secret = credentials()
    return hashlib.sha256(f"{access}\0{secret}".encode()).hexdigest()[:16]


def status() -> dict:
    """Whether keys are set and where they come from. Never a key."""
    record = _stored()
    saved = bool(record.get("accessKey") and record.get("secretKey"))
    panel = _panel_keys() if saved else None
    env_access = bool(getattr(settings, "AWS_ACCESS_KEY_ID", None))
    env_secret = bool(getattr(settings, "AWS_SECRET_ACCESS_KEY", None))
    if panel:
        source = "panel"
        access_set = secret_set = True
    elif env_access or env_secret:
        source = "env"
        access_set, secret_set = env_access, env_secret
    else:
        source = None
        access_set = secret_set = False
    return {
        "accessKeySet": access_set,
        "secretKeySet": secret_set,
        "source": source,
        "accessKeyHint": record.get("accessKeyHint", "") if panel else "",
        "panelKeysSaved": saved,
        # Saved in the console but cannot be read (encryption key changed).
        "panelKeysUnreadable": saved and panel is None,
        "updatedAt": record.get("updatedAt"),
    }


def _clean_key(raw, field: str) -> str:
    if not isinstance(raw, str):
        raise ValidationError({field: "Enter the key."})
    value = raw.strip()
    if not MIN_LEN <= len(value) <= MAX_LEN or any(c.isspace() for c in value) or not value.isprintable():
        raise ValidationError({field: f"{MIN_LEN}–{MAX_LEN} characters, no spaces."})
    return value


@transaction.atomic
def save(*, user, data, check) -> dict:
    """Save both keys (encrypted). ``check(access, secret)`` must pass unless
    ``force``; it returns check_connection's result."""
    if not isinstance(data, dict):
        raise ValidationError({"keys": "Expected a JSON object."})
    access = _clean_key(data.get("accessKey"), "accessKey")
    secret = _clean_key(data.get("secretKey"), "secretKey")
    if data.get("force") is not True:
        result = check(access, secret)
        if not result.get("ok"):
            raise ValidationError({"keys": result.get("message") or "The keys could not open the bucket.", "code": result.get("code", "error")})
    from django.utils import timezone

    hint = access[-4:]
    row = PlatformSetting.objects.select_for_update().filter(key=SECRETS_KEY).first() or PlatformSetting(key=SECRETS_KEY)
    had = bool(row.pk)
    row.value = {
        "accessKey": _encrypt(access),
        "secretKey": _encrypt(secret),
        "accessKeyHint": hint,
        "updatedAt": timezone.now().isoformat(),
    }
    row.updated_by = user if getattr(user, "is_authenticated", False) else None
    row.save()
    PlatformSettingChange.objects.create(
        key=SECRETS_KEY,
        previous_value={"keysSaved": had},
        new_value={"keysSaved": True, "accessKeyHint": hint},
        reason=(data.get("reason") or "")[:500] if isinstance(data.get("reason"), str) else "",
        changed_by=row.updated_by,
    )
    transaction.on_commit(_refresh)
    return status()


def clear(*, user) -> dict:
    row = PlatformSetting.objects.filter(key=SECRETS_KEY).first()
    if row is not None:
        PlatformSettingChange.objects.create(
            key=SECRETS_KEY,
            previous_value={"keysSaved": True},
            new_value=None,
            reason="",
            changed_by=user if getattr(user, "is_authenticated", False) else None,
        )
        row.delete()
        transaction.on_commit(_refresh)
    return status()


def _refresh() -> None:
    try:
        cache.set(CACHE_KEY, _load(), CACHE_TTL)
    except Exception:  # noqa: BLE001
        pass
    forget_local()
