"""Ready-made menu pictures: superusers fill the bank, owners get suggestions."""
import io
import uuid
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.tests.helpers import make_branch, make_tenant, make_user
from menu.models import CatalogCategory, CatalogItem, MenuCategory, MenuItem, MenuPicture
from tenants.models import Tenant
from uploads.models import UploadAsset

ADMIN = "/api/superadmin/menu-pictures/"


class MenuPictureTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user(is_superuser=True, is_staff=True)
        self.owner, self.tenant = make_tenant()
        Tenant.objects.filter(pk=self.tenant.pk).update(business_types=["restaurant"])
        self.branch = make_branch(self.tenant)
        self.client = APIClient()
        self.client.force_authenticate(self.owner)

    def asset(self):
        return UploadAsset.objects.create(
            tenant_id=None, created_by=self.root, purpose="catalog_image", mime_type="image/png", byte_size=10,
            storage_key=f"users/{self.root.pk}/assets/{uuid.uuid4()}/original", status="ready",
            entity_type="catalog", expires_at=timezone.now() + timedelta(days=1),
        )

    def picture(self, name, **fields):
        return MenuPicture.objects.create(name=name, image_asset=self.asset(), **fields)

    def url(self, tail=""):
        return f"/api/menu/branches/{self.branch.id}/pictures/{tail}"

    def suggest(self, **params):
        res = self.client.get(self.url(), params)
        self.assertEqual(res.status_code, 200, res.content)
        return [(row["name"], row["reason"]) for row in res.json()["results"]]

    def test_superuser_manages_the_bank(self):
        self.assertEqual(self.client.get(ADMIN).status_code, 403)
        self.client.force_authenticate(self.root)
        self.assertEqual(self.client.post(ADMIN, {"name": "کباب"}, format="json").status_code, 400)
        asset = self.asset()
        res = self.client.post(ADMIN, {
            "name": "کباب کوبیده", "image_asset_id": str(asset.id), "business_types": ["restaurant"],
            "keywords": [" kebab ", "kebab", ""], "category_words": ["کباب‌ها"],
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        body = res.json()
        self.assertEqual((body["keywords"], body["category_words"]), (["kebab"], ["کباب‌ها"]))
        detail = f"{ADMIN}{body['id']}/"
        self.assertEqual(self.client.patch(detail, {"image_asset_id": None}, format="json").status_code, 400)
        self.assertEqual(self.client.patch(detail, {"is_active": False}, format="json").status_code, 200)
        self.assertEqual(len(self.client.get(ADMIN).json()), 1)
        self.assertEqual(self.client.delete(detail).status_code, 204)
        asset.refresh_from_db()
        self.assertEqual(asset.status.lower(), "detached")

    def test_best_match_first_then_the_category(self):
        self.picture("پیتزا پپرونی", category_words=["پیتزا"])
        self.picture("پیتزا مخلوط", translations={"en": {"name": "Mixed pizza"}}, category_words=["پیتزا"])
        self.picture("چای", keywords=["Tea"])
        category = MenuCategory.objects.create(branch=self.branch, name="پیتزاها")
        self.assertEqual(self.suggest(name="پيتزا پپرونى", category=str(category.id)),
                         [("پیتزا پپرونی", "name"), ("پیتزا مخلوط", "category")])
        self.assertEqual(self.suggest(name="پیتزا پپرونی ویژه"), [("پیتزا پپرونی", "similar")])
        self.assertEqual(self.suggest(name="mixed pizzas"), [("پیتزا مخلوط", "similar")])
        self.assertEqual({name for name, _ in self.suggest(category=str(category.id))}, {"پیتزا پپرونی", "پیتزا مخلوط"})
        self.assertEqual(self.suggest(name="tea"), [("چای", "name")])
        self.assertEqual(self.suggest(name="", category=""), [])
        self.assertEqual(len(self.suggest(search="")), 3)
        self.assertEqual(self.suggest(search="پپرونی"), [("پیتزا پپرونی", "search")])

    def test_cold_and_hot_drinks_are_not_mixed_up(self):
        self.picture("لاته", category_words=["نوشیدنی گرم"])
        self.picture("لیموناد", category_words=["نوشیدنی سرد"])
        category = MenuCategory.objects.create(branch=self.branch, name="نوشیدنی‌های سرد")
        self.assertEqual(self.suggest(name="موهیتو", category=str(category.id)), [("لیموناد", "category")])

    def test_only_active_pictures_for_this_kind_of_business(self):
        self.picture("برگر", business_types=["restaurant"])
        self.picture("برگر سالن", business_types=["beauty_salon"])
        self.picture("برگر خاموش", is_active=False)
        self.assertEqual(self.suggest(name="برگر"), [("برگر", "name")])

    def test_menu_library_pictures_count_too(self):
        category = CatalogCategory.objects.create(name="سوپ", image_asset=self.asset())
        CatalogItem.objects.create(name="سوپ جو", category=category, image_asset=self.asset())
        mine = MenuCategory.objects.create(branch=self.branch, name="سوپ‌ها")
        self.assertEqual(self.suggest(name="سوپ جو", category=str(mine.id)), [("سوپ جو", "name"), ("سوپ", "category")])

    def test_another_branch_is_off_limits(self):
        stranger, _ = make_tenant()
        picture = self.picture("برگر")
        self.client.force_authenticate(stranger)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.assertEqual(
            self.client.post(self.url("copy/"), {"asset": str(picture.image_asset_id)}, format="json").status_code, 403)

    def test_a_picked_picture_is_copied_and_saved_on_the_item(self):
        picture = self.picture("برگر")
        category = MenuCategory.objects.create(branch=self.branch, name="برگرها")
        with mock.patch("uploads.services.copy.open_object", lambda key: io.BytesIO(b"x")), \
                mock.patch("uploads.services.copy.save_bytes"):
            res = self.client.post(self.url("copy/"), {"asset": str(picture.image_asset_id)}, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        copy = UploadAsset.objects.get(pk=res.json()["asset_id"])
        self.assertEqual((copy.purpose, copy.tenant_id), ("menu_item", self.tenant.id))
        with mock.patch("uploads.storage.PlatformS3Storage.url", lambda self, name, **kw: f"https://cdn.test/{name}"):
            res = self.client.post("/api/menu/items/", {
                "branch_id": str(self.branch.id), "category_id": str(category.id), "name": "برگر", "price": "1000",
                "image_asset_id": str(copy.id),
            }, format="json")
        self.assertIn(res.status_code, (200, 201), res.content)
        self.assertEqual(MenuItem.objects.get(branch=self.branch).image_asset_id, copy.id)

    def test_a_picture_that_is_not_offered_cannot_be_copied(self):
        picture = self.picture("ناخن", business_types=["beauty_salon"])
        for asset in (picture.image_asset_id, uuid.uuid4()):
            res = self.client.post(self.url("copy/"), {"asset": str(asset)}, format="json")
            self.assertEqual(res.status_code, 400)
