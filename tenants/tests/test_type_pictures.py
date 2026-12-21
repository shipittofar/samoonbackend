"""Placeholder picture per business type: superusers set it, everyone reads it."""
import uuid
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.tests.helpers import make_user
from tenants.models import BusinessTypePicture
from uploads.models import UploadAsset

ADMIN = "/api/superadmin/type-pictures/"
PUBLIC = "/api/branches/type-pictures/"


class TypePictureTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user(is_superuser=True, is_staff=True)
        self.client = APIClient()

    def asset(self):
        return UploadAsset.objects.create(
            tenant_id=None, created_by=self.root, purpose="catalog_image", mime_type="image/png", byte_size=10,
            storage_key=f"users/{self.root.pk}/assets/{uuid.uuid4()}/original", status="ready",
            entity_type="catalog", expires_at=timezone.now() + timedelta(days=1),
        )

    @mock.patch.object(UploadAsset, "public_url", lambda self: f"https://cdn.test/{self.id}.png")
    def test_superuser_sets_replaces_and_removes(self):
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.get(ADMIN).status_code, 403)
        self.client.force_authenticate(self.root)
        rows = self.client.get(ADMIN).json()
        self.assertIn("restaurant", [r["business_type"] for r in rows])
        self.assertTrue(all(r["image_url"] is None for r in rows))

        first = self.asset()
        res = self.client.put(f"{ADMIN}cafe/", {"image_asset_id": str(first.id)}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(APIClient().get(PUBLIC).json(), {"cafe": f"https://cdn.test/{first.id}.png"})

        second = self.asset()
        self.client.put(f"{ADMIN}cafe/", {"image_asset_id": str(second.id)}, format="json")
        first.refresh_from_db()
        self.assertEqual(first.status.lower(), "detached")
        self.assertEqual(APIClient().get(PUBLIC).json(), {"cafe": f"https://cdn.test/{second.id}.png"})

        self.assertEqual(self.client.delete(f"{ADMIN}cafe/").status_code, 200)
        self.assertFalse(BusinessTypePicture.objects.exists())
        self.assertEqual(APIClient().get(PUBLIC).json(), {})

    def test_unknown_type(self):
        self.client.force_authenticate(self.root)
        res = self.client.put(f"{ADMIN}spaceship/", {"image_asset_id": str(self.asset().id)}, format="json")
        self.assertEqual(res.status_code, 404)
