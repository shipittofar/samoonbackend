"""Encrypt AI provider API keys at rest.

The key comes from AI_KEYS_SECRET (any long random string). Without it the
Django SECRET_KEY is used, which means rotating SECRET_KEY makes stored
provider keys unreadable: set AI_KEYS_SECRET in production.
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


class SecretUnreadable(Exception):
    """The stored key was encrypted with a different secret."""


def _fernet() -> Fernet:
    secret = (getattr(settings, "AI_KEYS_SECRET", "") or settings.SECRET_KEY or "").encode()
    if not secret:
        raise SecretUnreadable("No AI_KEYS_SECRET or SECRET_KEY configured.")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret).digest()))


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode() if value else ""


def decrypt(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise SecretUnreadable("Re-enter this provider's API key.") from exc


def hint(value: str) -> str:
    """Last 4 characters, the only part ever shown again."""
    return value[-4:] if value else ""
