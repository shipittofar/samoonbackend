"""Bulk insert: every row's branch must be one the user may edit."""

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from menu.models import MenuCategory, MenuItem
from menu.tests.test_tags import make_branch_for_user, make_category, make_user


class BulkInsertBranchCheckTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner = make_user(suffix="owner")
        self.stranger = make_user(suffix="stranger")
        self.branch = make_branch_for_user(self.owner)
        self.other_branch = make_branch_for_user(self.stranger)
        self.category = make_category(self.branch)
        self.other_category = make_category(self.other_branch)
        self.client.force_authenticate(self.owner)

    def item(self, branch, category, name):
        return {"branch_id": str(branch.id), "category_id": str(category.id), "name": name, "price": "10.00"}

    def test_items_in_another_owners_branch_are_refused(self):
        res = self.client.post(
            "/api/menu/items/bulk-insert/",
            {"items": [self.item(self.branch, self.category, "Mine"),
                       self.item(self.other_branch, self.other_category, "Planted")]},
            format="json",
        )
        self.assertEqual(res.status_code, 403, res.content)
        self.assertFalse(MenuItem.objects.filter(name__in=["Mine", "Planted"]).exists())

    def test_categories_in_another_owners_branch_are_refused(self):
        res = self.client.post(
            "/api/menu/categories/bulk-insert/",
            {"categories": [{"branch_id": str(self.branch.id), "name": "Mine"},
                            {"branch_id": str(self.other_branch.id), "name": "Planted"}]},
            format="json",
        )
        self.assertEqual(res.status_code, 403, res.content)
        self.assertFalse(MenuCategory.objects.filter(name__in=["Mine", "Planted"]).exists())

    def test_own_branch_still_works(self):
        res = self.client.post(
            "/api/menu/items/bulk-insert/",
            {"items": [self.item(self.branch, self.category, "A"), self.item(self.branch, self.category, "B")]},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(MenuItem.objects.filter(branch=self.branch).count(), 2)
        res = self.client.post(
            "/api/menu/categories/bulk-insert/",
            {"categories": [{"branch_id": str(self.branch.id), "name": "Drinks"}]},
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.content)
