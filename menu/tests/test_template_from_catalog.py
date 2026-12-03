"""Ready-made menus built from the menu library, applied step by step."""
import importlib

from django.apps import apps as django_apps
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import make_branch, make_tenant, make_user
from menu.models import CatalogCategory, CatalogItem, CatalogTag, MenuCategory, MenuItem, MenuTemplate, Tag
from tenants.models import Tenant


class TemplateFromCatalogTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.root = make_user(is_superuser=True, is_staff=True)
        self.owner, self.tenant = make_tenant()
        Tenant.objects.filter(pk=self.tenant.pk).update(business_types=["cafe"])
        self.branch = make_branch(self.tenant)
        self.second = make_branch(self.tenant)

        self.hot = CatalogCategory.objects.create(name="نوشیدنی گرم", sort_order=1, translations={"en": {"name": "Hot drinks"}})
        self.sweet = CatalogCategory.objects.create(name="دسر", sort_order=2, translations={"en": {"name": "Desserts"}})
        vegan = CatalogTag.objects.create(name="گیاهی")
        self.latte = CatalogItem.objects.create(name="لاته", category=self.hot, suggested_price="120000",
                                                translations={"en": {"name": "Latte"}})
        self.latte.tags.add(vegan)
        self.mocha = CatalogItem.objects.create(name="موکا", category=self.hot, suggested_price="130000", sort_order=2)
        # Offered only to restaurants in the library, but part of this cafe menu: the menu decides.
        self.cake = CatalogItem.objects.create(name="کیک", category=self.sweet, suggested_price="90000",
                                               business_types=["restaurant"])
        self.hidden = CatalogItem.objects.create(name="قدیمی", category=self.sweet, is_active=False)

        self.client.force_authenticate(self.root)
        res = self.client.post("/api/superadmin/menu-templates/", {
            "name": "کافه‌ی ساده", "business_type": "cafe",
            "item_ids": [str(i.id) for i in (self.latte, self.mocha, self.cake, self.hidden)],
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.template_id = res.json()["id"]
        self.client.force_authenticate(self.owner)

    def url(self, suffix=""):
        return f"/api/menu/branches/{self.branch.id}/templates/{suffix}"

    def test_preview_has_sections_with_items_in_the_owner_language(self):
        [menu] = self.client.get(self.url(), {"language": "en"}).json()
        self.assertEqual((menu["item_count"], menu["new_item_count"]), (3, 3))  # the inactive one is left out
        self.assertEqual([c["name"] for c in menu["categories"]], ["Hot drinks", "Desserts"])
        self.assertEqual([i["name"] for i in menu["categories"][0]["items"]], ["Latte", "موکا"])
        self.assertEqual(menu["categories"][0]["items"][0]["tags"], ["گیاهی"])

    def test_apply_the_chosen_items_with_owner_prices_to_two_branches(self):
        res = self.client.post(self.url(f"{self.template_id}/apply/"), {
            "item_ids": [str(self.latte.id), str(self.cake.id)],
            "prices": {str(self.latte.id): "125000"},
            "branch_ids": [str(self.second.id)],
        }, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["branches"], 2)
        for branch in (self.branch, self.second):
            names = set(MenuItem.all_objects.filter(branch=branch).values_list("name", flat=True))
            self.assertEqual(names, {"لاته", "کیک"})
            self.assertEqual(str(MenuItem.all_objects.get(branch=branch, name="لاته").price), "125000.00")
            self.assertEqual(MenuCategory.objects.filter(branch=branch).count(), 2)
            self.assertTrue(Tag.objects.filter(branch=branch, name="گیاهی").exists())
        [menu] = self.client.get(self.url()).json()
        self.assertEqual(menu["new_item_count"], 1)  # only mocha is left

    def test_apply_everything_by_default_and_twice_adds_nothing_twice(self):
        first = self.client.post(self.url(f"{self.template_id}/apply/"), {}, format="json").json()
        self.assertEqual(first["created"]["items"], 3)
        again = self.client.post(self.url(f"{self.template_id}/apply/"), {}, format="json").json()
        self.assertEqual((again["created"]["items"], again["skipped"]["items"]), (0, 3))

    def test_items_outside_the_menu_or_strangers_are_refused(self):
        outsider = CatalogItem.objects.create(name="X", category=self.hot)
        res = self.client.post(self.url(f"{self.template_id}/apply/"), {"item_ids": [str(outsider.id)]}, format="json")
        self.assertEqual(res.status_code, 400)
        self.client.force_authenticate(make_user())
        res = self.client.post(self.url(f"{self.template_id}/apply/"), {}, format="json")
        self.assertEqual(res.status_code, 403)
        self.assertFalse(MenuItem.all_objects.filter(branch=self.branch).exists())

    def test_inactive_menu_is_not_offered_or_applied(self):
        MenuTemplate.objects.filter(pk=self.template_id).update(is_active=False)
        self.assertEqual(self.client.get(self.url()).json(), [])
        self.assertEqual(self.client.post(self.url(f"{self.template_id}/apply/"), {}, format="json").status_code, 400)


class TemplateMigrationTests(TestCase):
    """0020 turns an old JSON menu into library entries (reusing what exists)."""

    def test_old_menus_become_library_items(self):
        existing = CatalogCategory.objects.create(name="قهوه", business_types=["restaurant"],
                                                  translations={"en": {"name": "coffee"}})
        template = MenuTemplate.objects.create(name="Old", business_type="cafe", content={"categories": [
            {"name": "Coffee", "items": [
                {"name": "Latte", "price": "3.5", "preparation_time": 4},
                {"name": "Bad price", "price": "abc", "calories": -1},
            ]},
            {"name": "Tea", "description": "Leaves", "items": [{"name": "Green tea", "price": 2}]},
            {"name": "", "items": [{"name": "Lost"}]},
            "junk",
        ]})
        module = importlib.import_module("menu.migrations.0020_templates_to_catalog")
        module.forwards(django_apps, None)
        module.forwards(django_apps, None)  # running again changes nothing

        items = {i.name: i for i in template.catalog_items.all()}
        self.assertEqual(set(items), {"Latte", "Bad price", "Green tea"})
        self.assertEqual(items["Latte"].category_id, existing.id)
        self.assertEqual((str(items["Latte"].suggested_price), items["Latte"].preparation_time), ("3.50", 4))
        self.assertEqual((str(items["Bad price"].suggested_price), items["Bad price"].calories), ("0.00", None))
        self.assertEqual(items["Green tea"].category.description, "Leaves")
        self.assertEqual(items["Green tea"].business_types, ["cafe"])
        existing.refresh_from_db()
        self.assertEqual(existing.business_types, ["restaurant", "cafe"])
        self.assertEqual(CatalogItem.objects.count(), 3)
        self.assertEqual(template.content["categories"][0]["name"], "Coffee")  # kept as a record
