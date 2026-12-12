"""Phase 7: a picture under a floor (the architect's plan) to draw over,
faded; shown to guests only when the business says so."""
import uuid
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from floorplans.models import Floor
from floorplans.tests.test_floorplans import api, layout, table
from orders.tests.test_console_websocket import make_branch, make_tenant_with_owner, make_user
from core.exceptions.uploads import UploadPermissionDeniedException
from uploads.authorization import assert_purpose_authorized
from uploads.models import UploadAsset, UploadAssetStatus
from uploads.purposes import get_purpose

# Picture URLs without the object store (it is not reachable from tests).
MEMORY_STORAGE = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


@override_settings(STORAGES=MEMORY_STORAGE)
class FloorBackgroundTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, name="Valiasr")
        self.url = f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{self.branch.id}/"
        self.public_url = f"/api/floor-plans/branches/{self.branch.id}/"

    def asset(self, *, tenant=None, purpose="floor_plan_background", status=UploadAssetStatus.READY):
        key = f"uploads/{uuid.uuid4().hex}.webp"
        return UploadAsset.objects.create(
            tenant=tenant or self.tenant, created_by=self.owner, purpose=purpose, mime_type="image/webp",
            byte_size=1000, storage_key=key, status=status, expires_at=timezone.now() + timedelta(days=1),
            entity_type="branch", entity_id=str(self.branch.id),
        )

    def save(self, background=..., version=None, floor_id=None, user=None):
        floor = layout(table("T1"))
        if floor_id:
            floor["id"] = str(floor_id)
        if background is not ...:
            floor["background"] = background
        if version is None:
            version = api(self.owner).get(self.url).data["version"]
        return api(user or self.owner).put(self.url, {"version": version, "floors": [floor]}, format="json")

    def bg(self, asset, **over):
        return {"asset_id": str(asset.id), "x": 0, "y": 0, "width": 1000, "height": 800, "opacity": 30, **over}

    def test_set_move_and_remove(self):
        first = self.asset()
        res = self.save(self.bg(first))
        self.assertEqual(res.status_code, 200, res.content)
        floor_id = res.data["floors"][0]["id"]
        bg = res.data["floors"][0]["background"]
        self.assertEqual((bg["asset_id"], bg["width"], bg["opacity"], bg["public"]), (first.id, 1000, 30, False))
        self.assertTrue(bg["url"].endswith(first.storage_key))
        first.refresh_from_db()
        self.assertEqual((first.status, first.attached_to_id), (UploadAssetStatus.ATTACHED, str(floor_id)))

        # Left out: kept as it is (older editors do not know about it).
        res = self.save(floor_id=floor_id)
        self.assertEqual(res.data["floors"][0]["background"]["asset_id"], first.id)

        # Moved and faded differently; the same upload stays.
        res = self.save(self.bg(first, x=50, opacity=60, public=True), floor_id=floor_id)
        bg = res.data["floors"][0]["background"]
        self.assertEqual((bg["x"], bg["opacity"], bg["public"]), (50, 60, True))

        # A new picture lets go of the old one.
        second = self.asset()
        self.save(self.bg(second), floor_id=floor_id)
        first.refresh_from_db()
        self.assertEqual(first.status, UploadAssetStatus.DETACHED)

        res = self.save(None, floor_id=floor_id)
        self.assertIsNone(res.data["floors"][0]["background"])
        second.refresh_from_db()
        self.assertEqual(second.status, UploadAssetStatus.DETACHED)

    def test_removed_floor_lets_go_of_its_picture(self):
        asset = self.asset()
        self.save(self.bg(asset))
        version = api(self.owner).get(self.url).data["version"]
        res = api(self.owner).put(self.url, {"version": version, "floors": []}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        asset.refresh_from_db()
        self.assertEqual(asset.status, UploadAssetStatus.DETACHED)

    def test_only_this_business_pictures_for_floors(self):
        other_owner, other_tenant = make_tenant_with_owner()
        res = self.save(self.bg(self.asset(tenant=other_tenant)))
        self.assertEqual(res.status_code, 403, res.content)
        res = self.save(self.bg(self.asset(purpose="branch_cover")))
        self.assertEqual(res.status_code, 400, res.content)
        res = self.save(self.bg(self.asset(status=UploadAssetStatus.INITIATED)))
        self.assertGreaterEqual(res.status_code, 400)
        self.assertFalse(Floor.objects.filter(background_asset__isnull=False).exists())

    def test_guests_see_it_only_when_shown_to_them(self):
        asset = self.asset()
        floor_id = self.save(self.bg(asset)).data["floors"][0]["id"]
        self.assertIsNone(api(make_user()).get(self.public_url).data["floors"][0]["background"])
        self.save(self.bg(asset, public=True), floor_id=floor_id)
        bg = api(make_user()).get(self.public_url).data["floors"][0]["background"]
        self.assertEqual((bg["public"], bg["opacity"]), (True, 30))
        self.assertNotIn("asset_id", bg)

    def test_copies_leave_the_picture_behind(self):
        self.save(self.bg(self.asset()))
        target = make_branch(self.tenant, name="Tajrish")
        res = api(self.owner).post(f"{self.url}copy/", {"branch_ids": [str(target.id)]}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        copied = api(self.owner).get(
            f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{target.id}/"
        ).data["floors"][0]
        self.assertIsNone(copied["background"])
        self.assertEqual([t["code"] for t in copied["tables"]], ["T1"])

    def test_upload_for_a_floor_needs_the_editors_permission(self):
        policy = get_purpose("floor_plan_background")
        where = {"policy": policy, "tenant_id": self.tenant.id, "branch_id": self.branch.id}
        self.assertEqual(assert_purpose_authorized(user=self.owner, **where), self.branch)
        with self.assertRaises(UploadPermissionDeniedException):
            assert_purpose_authorized(user=make_user(), **where)
        body = {
            "purpose": "floor_plan_background", "filename": "plan.png", "mime_type": "image/png", "byte_size": 1000,
            "tenant_id": str(self.tenant.id), "branch_id": str(self.branch.id),
        }
        self.assertEqual(api(make_user()).post("/api/uploads/initiate/", body, format="json").status_code, 403)
