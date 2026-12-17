"""Switching a category off hides it and its items from customers, not from the console."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from accounts.selectors.favorite_dal import FavoriteDataAccessLayer
from core.exceptions import MenuItemNotFoundException
from menu.models import MenuCategory
from menu.tests.test_tags import make_branch_for_user, make_category, make_item, make_user
from orders.services.orders_bll import OrdersBusinessLogicLayer


class CategoryActiveTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner = make_user(suffix="owner")
        self.branch = make_branch_for_user(self.owner)
        self.category = make_category(self.branch)
        self.item = make_item(self.branch, self.category, name="Kebab")
        self.client.force_authenticate(self.owner)
        self.public = APIClient()

    def edit(self, data, format="json"):
        url = f"/api/menu/update-categories/{self.branch.id}/categories/{self.category.id}/"
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.patch(url, data, format=format)
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def public_counts(self):
        b, c = self.branch.id, self.category.id
        return [len(self.public.get(f"/api/menu/{path}").json()["results"]) for path in (
            f"categories/{b}/", f"{b}/categories-with-items/", f"items/branches/{b}/",
            f"items/branches/{b}/?search=kebab", f"{b}/categories/{c}/items/", f"{b}/items/active/",
        )]

    def test_hides_and_shows_everywhere(self):
        self.assertEqual(self.public_counts(), [1] * 6)  # also fills the caches
        self.assertFalse(self.edit({"is_active": False})["is_active"])
        self.assertEqual(self.public_counts(), [0] * 6)
        for path in (f"categories/{self.branch.id}/{self.category.id}/",
                     f"items/{self.item.id}/?branch_id={self.branch.id}",
                     f"{self.branch.id}/categories/{self.category.id}/items/{self.item.id}/"):
            self.assertIn(self.public.get(f"/api/menu/{path}").status_code, (400, 404), path)
        rows = self.client.get(f"/api/menu/console-menu/categories/{self.branch.id}/").json()
        rows = rows["results"] if isinstance(rows, dict) else rows
        self.assertEqual([r["is_active"] for r in rows], [False])
        self.item.refresh_from_db()
        self.assertTrue(self.item.is_active)  # its own switch is untouched

        self.edit({"is_active": True})
        self.assertEqual(self.public_counts(), [1] * 6)

    def test_cannot_be_ordered_or_saved_as_favorite(self):
        lines = [{"menu_item_id": self.item.id}]
        bll = OrdersBusinessLogicLayer()
        self.assertEqual(len(bll._load_and_validate_menu_items(self.branch.tenant, lines)), 1)
        self.assertIsNotNone(FavoriteDataAccessLayer.get_favoritable_menu_item(self.item.id))
        self.edit({"is_active": False})
        with self.assertRaises(MenuItemNotFoundException):
            bll._load_and_validate_menu_items(self.branch.tenant, lines)
        self.assertIsNone(FavoriteDataAccessLayer.get_favoritable_menu_item(self.item.id))

    def test_form_posts_without_the_switch_leave_it_alone(self):
        self.assertTrue(self.edit({"name": "Grill"}, format="multipart")["is_active"])
        res = self.client.post("/api/menu/categories/", {"branch_id": str(self.branch.id), "name": "New"}, format="multipart")
        self.assertEqual((res.status_code, res.json()["is_active"]), (201, True))
        res = self.client.post("/api/menu/categories/", {"branch_id": str(self.branch.id), "name": "Off", "is_active": False}, format="json")
        self.assertFalse(MenuCategory.objects.get(pk=res.json()["id"]).is_active)
