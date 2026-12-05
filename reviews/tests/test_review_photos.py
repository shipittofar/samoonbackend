"""Photos on reviews: the customer's own uploads, at most four, hideable one by one."""
import io

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from access.tests.helpers import make_tenant, make_user
from uploads.models import UploadAsset
from uploads.object_store import save_bytes


def png(color=(200, 120, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), color).save(buf, format="PNG")
    return buf.getvalue()


@override_settings(CELERY_TASK_ALWAYS_EAGER=True, CELERY_TASK_EAGER_PROPAGATES=True)
class ReviewPhotoTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner, self.tenant = make_tenant()
        self.customer = make_user(first_name="Mina")
        self.base = f"/api/tenants/{self.tenant.id}/reviews/"

    def upload(self, user, purpose="review_photo", color=(200, 120, 40)) -> str:
        blob = png(color)
        self.client.force_authenticate(user)
        res = self.client.post("/api/uploads/initiate/", {
            "purpose": purpose, "filename": "dish.png", "mime_type": "image/png", "byte_size": len(blob),
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        asset = UploadAsset.objects.get(pk=res.data["asset_id"])
        save_bytes(asset.storage_key, SimpleUploadedFile("x.png", blob, content_type="image/png"), content_type="image/png", public=True)
        done = self.client.post(f"/api/uploads/{asset.id}/complete/")
        self.assertEqual(done.data["status"], "ready", done.content)
        return str(asset.id)

    def write(self, user, body, expected=None):
        self.client.force_authenticate(user)
        res = self.client.post(self.base, body, format="json")
        if expected is not None:
            self.assertEqual(res.status_code, expected, res.content)
        return res

    def test_customer_adds_photos_and_everyone_sees_them(self):
        ids = [self.upload(self.customer, color=(i * 40, 80, 80)) for i in range(2)]
        review = self.write(self.customer, {"rating": 5, "comment": "Look!", "photoAssetIds": ids}, 201).json()
        self.assertEqual(len(review["images"]), 2)
        self.assertTrue(all(p["thumbnailUrl"] for p in review["photos"]))
        self.assertEqual(UploadAsset.objects.get(pk=ids[0]).status, "attached")
        self.client.force_authenticate(None)
        listed = self.client.get(self.base, {"with_photos": "true"}).json()
        self.assertEqual(listed["total"], 1)
        self.assertEqual(len(listed["reviews"][0]["images"]), 2)

    def test_with_photos_filter_leaves_out_reviews_without_any(self):
        self.write(make_user(), {"rating": 4, "comment": "No pictures"}, 201)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(self.base, {"with_photos": "true"}).json()["total"], 0)
        self.assertEqual(self.client.get(self.base).json()["total"], 1)

    def test_limits_and_ownership(self):
        five = [self.upload(self.customer, color=(i * 30, 10, 10)) for i in range(5)]
        self.write(self.customer, {"rating": 5, "photoAssetIds": five}, 400)
        stranger_photo = self.upload(make_user())
        self.assertEqual(self.write(self.customer, {"rating": 5, "photoAssetIds": [stranger_photo]}).status_code, 403)
        avatar = self.upload(self.customer, purpose="user_avatar")
        self.write(self.customer, {"rating": 5, "photoAssetIds": [avatar]}, 400)  # wrong kind of upload

    def test_editing_replaces_photos_and_releases_the_removed_one(self):
        first, second = self.upload(self.customer), self.upload(self.customer, color=(1, 2, 3))
        self.write(self.customer, {"rating": 4, "photoAssetIds": [first, second]}, 201)
        updated = self.write(self.customer, {"rating": 5, "photoAssetIds": [second]}, 200).json()
        self.assertEqual(len(updated["images"]), 1)
        self.assertEqual(UploadAsset.objects.get(pk=first).status, "detached")
        # Writing again without photoAssetIds keeps the photos.
        kept = self.write(self.customer, {"rating": 3, "comment": "Changed my mind"}, 200).json()
        self.assertEqual(len(kept["images"]), 1)

    def test_business_hides_one_photo(self):
        ids = [self.upload(self.customer), self.upload(self.customer, color=(9, 9, 9))]
        review = self.write(self.customer, {"rating": 2, "photoAssetIds": ids}, 201).json()
        photo_id = review["photos"][0]["id"]
        url = f"{self.base}{review['id']}/photos/{photo_id}/"
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.patch(url, {"hidden": True}, format="json").status_code, 403)
        self.client.force_authenticate(self.owner)
        managed = self.client.patch(url, {"hidden": True}, format="json").json()
        self.assertEqual([p["hidden"] for p in managed["photos"]], [True, False])
        self.client.force_authenticate(None)
        public = self.client.get(self.base).json()["reviews"][0]
        self.assertEqual((len(public["images"]), len(public["photos"])), (1, 1))
        self.client.force_authenticate(self.owner)
        console = self.client.get(self.base, {"status": "all"}).json()["reviews"][0]
        self.assertEqual(len(console["photos"]), 2)  # the business still sees what it hid
        self.assertEqual(self.client.patch(f"{self.base}{review['id']}/photos/{review['id']}/", {"hidden": True}, format="json").status_code, 404)
