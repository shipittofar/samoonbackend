from unittest import mock

from django.conf import settings
from django.db import OperationalError
from django.test import TestCase
from rest_framework.test import APIClient


class ReadinessTests(TestCase):
    def test_ready_without_signing_in(self):
        response = APIClient().get("/api/core/ready/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"status": "ready", "database": "ok", "cache": "ok"})

    def test_503_when_the_database_is_down(self):
        with mock.patch("core.api.views.core.connection") as connection:
            connection.cursor.side_effect = OperationalError("down")
            response = APIClient().get("/api/core/ready/")
            alive = APIClient().get("/api/core/health/")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data["database"], "down")
        self.assertEqual(alive.status_code, 200)

    def test_still_ready_when_only_redis_is_down(self):
        with mock.patch("core.api.views.core.cache") as cache:
            cache.get.return_value = None  # what django-redis answers when Redis is gone
            response = APIClient().get("/api/core/ready/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["cache"], "down")

    def test_shared_docker_name_is_an_allowed_host(self):
        self.assertIn("samoon-api", settings.ALLOWED_HOSTS)
