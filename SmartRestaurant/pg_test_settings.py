"""The test settings on PostgreSQL 17.2, the database production runs.

``test_settings`` (SQLite in memory) stays the quick way to run a few tests. Row
locks, triggers and constraint checks do not exist, or differ, on SQLite, so
``scripts/run_tests.py`` and CI use these.
"""
import os

from SmartRestaurant.test_settings import *  # noqa: F401,F403

# Its own variables on purpose: POSTGRES_* (the real database) is never read.
_HOST = os.environ.get("TEST_PG_HOST", "127.0.0.1")
if _HOST not in ("127.0.0.1", "localhost", "::1"):
    raise RuntimeError("Tests only run against a PostgreSQL server on this machine.")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "postgres",
        "USER": os.environ.get("TEST_PG_USER", "postgres"),
        "PASSWORD": os.environ.get("TEST_PG_PASSWORD", ""),
        "HOST": _HOST,
        "PORT": os.environ.get("TEST_PG_PORT", "5432"),
        "TEST": {"NAME": os.environ.get("TEST_PG_NAME", "test_samoon")},
    }
}
# Notes every result for scripts/run_tests.py; without it, Django's own runner.
TEST_RUNNER = "SmartRestaurant.recording_runner.RecordingRunner"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
