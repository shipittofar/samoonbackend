import logging

from django.core.cache import cache
from django.db import connection
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

logger = logging.getLogger(__name__)

READY_CACHE_KEY = "readiness-check"


@api_view(['GET'])
@authentication_classes([])
@permission_classes([AllowAny])
def health_check(request):
    return Response(status=status.HTTP_200_OK)


@api_view(['GET'])
@authentication_classes([])
@permission_classes([AllowAny])
def readiness_check(request):
    """Can this instance serve requests? 503 without the database.

    Redis is reported but does not fail the check: the cache degrades
    gracefully, so an instance without Redis still answers. `health/` stays a
    pure "the process is alive" check.
    """
    database_ok = _database_ok()
    return Response(
        {
            "status": "ready" if database_ok else "unavailable",
            "database": "ok" if database_ok else "down",
            "cache": "ok" if _cache_ok() else "down",
        },
        status=status.HTTP_200_OK if database_ok else status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def _database_ok() -> bool:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            return cursor.fetchone() is not None
    except Exception:  # noqa: BLE001 — any failure means "not ready"
        logger.warning("readiness: the database is not answering", exc_info=True)
        return False


def _cache_ok() -> bool:
    # Read back a value: django-redis swallows errors (IGNORE_EXCEPTIONS).
    try:
        cache.set(READY_CACHE_KEY, 1, 30)
        return cache.get(READY_CACHE_KEY) == 1
    except Exception:  # noqa: BLE001
        return False
