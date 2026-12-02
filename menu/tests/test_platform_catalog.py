"""Platform catalog: superusers build it, owners pick from it."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import make_branch, make_tenant, make_user
from menu.models import ExtraGroup, Extra, MenuCategory, MenuItem, Tag
from tenants.models import Tenant

ADMIN = "/api/superadmin/catalog"


class PlatformCatalogTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user(is_superuser=True, is_staff=True)
        self.client = APIClient()
        self.owner, self.tenant = make_tenant()
        Tenant.objects.filter(pk=self.tenant.pk).update(business_types=["cafe"])
        self.tenant.refresh_from_db()
        self.branch = make_branch(self.tenant)
        self.other_branch = make_branch(self.tenant)

        self.client.force_authenticate(self.root)
        self.hot = self.create("categories", {
            "name": "نوشیدنی گرم", "business_types": ["cafe"],
            "translations": {"en": {"name": "Hot drinks"}},
        })
        self.veg = self.create("tags", {"name": "گیاهی", "icon": "🌱", "color": "#2ecc71",
                                        "translations": {"en": {"name": "Vegan"}}})
        self.milk = self.create("extra-groups", {
            "name": "نوع شیر", "selection_type": "single",
            "translations": {"en": {"name": "Milk"}},
            "extras": [{"name": "شیر جو", "price": "20000", "translations": {"en": {"name": "Oat"}}},
                       {"name": "شیر کامل", "price": 0}],
        })
        self.latte = self.create("items", {
            "name": "لاته", "category": self.hot["id"], "suggested_price": "120000",
            "business_types": ["cafe"], "tags": [self.veg["id"]], "extra_groups": [self.milk["id"]],
            "translations": {"en": {"name": "Latte", "description": "Espresso and milk"}},
        })
        self.steak = self.create("items", {
            "name": "استیک", "category": self.hot["id"], "business_types": ["restaurant"],
        })

    def create(self, kind, body):
        res = self.client.post(f"{ADMIN}/{kind}/", body, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()

    def suggestions(self, kind, **params):
        self.client.force_authenticate(self.owner)
        res = self.client.get(f"/api/menu/branches/{self.branch.id}/catalog/{kind}/", params)
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def add(self, kind, ids, **extra):
        self.client.force_authenticate(self.owner)
        return self.client.post(
            f"/api/menu/branches/{self.branch.id}/catalog/import/", {"kind": kind, "ids": ids, **extra}, format="json"
        )

    def test_only_superusers_edit_the_catalog(self):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(f"{ADMIN}/tags/", {"name": "x"}, format="json").status_code, 403)
        self.assertEqual(self.client.get(f"{ADMIN}/tags/").status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get(f"/api/menu/branches/{self.branch.id}/catalog/items/").status_code, 401)

    def test_validation(self):
        bad = self.client.post(f"{ADMIN}/tags/", {"name": "x", "color": "red"}, format="json")
        self.assertEqual(bad.status_code, 400)
        bad = self.client.post(f"{ADMIN}/extra-groups/", {"name": "x", "extras": [{"name": "a"}, {"name": "A"}]}, format="json")
        self.assertEqual(bad.status_code, 400)
        bad = self.client.post(f"{ADMIN}/categories/", {"name": "x", "translations": {"de": {"name": "y"}}}, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.client.get(f"{ADMIN}/nope/").status_code, 400)
        # A category with items can't be deleted out from under them.
        self.assertEqual(self.client.delete(f"{ADMIN}/categories/{self.hot['id']}/").status_code, 400)

    def test_suggestions_follow_business_type_and_language(self):
        names = [row["name"] for row in self.suggestions("items")]
        self.assertEqual(names, ["لاته"])  # the restaurant-only item is not offered to a cafe
        latte = self.suggestions("items", language="en")[0]
        self.assertEqual((latte["name"], latte["category"], latte["suggested_price"]), ("Latte", "Hot drinks", "120000.00"))
        self.assertEqual(latte["tags"], ["Vegan"])
        self.assertEqual(latte["extra_groups"], ["Milk"])
        self.assertFalse(latte["already_added"])
        self.assertEqual(self.suggestions("items", search="لات")[0]["id"], self.latte["id"])
        self.assertEqual(self.suggestions("items", search="zzz"), [])

    def test_adding_an_item_brings_category_tags_and_options(self):
        res = self.add("items", [self.latte["id"]], prices={self.latte["id"]: "135000"})
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["created"], {"categories": 1, "items": 1, "tags": 1, "extra-groups": 1})
        item = MenuItem.all_objects.get(branch=self.branch, name="لاته")
        self.assertEqual(str(item.price), "135000.00")
        self.assertEqual(str(item.source_catalog_id), self.latte["id"])
        self.assertEqual(item.category.name, "نوشیدنی گرم")
        self.assertEqual([t.name for t in item.tags.all()], ["گیاهی"])
        group = ExtraGroup.objects.get(branch=self.branch)
        self.assertEqual(list(Extra.objects.filter(group=group).order_by("order").values_list("name", flat=True)), ["شیر جو", "شیر کامل"])
        self.assertTrue(item.item_extra_groups.filter(extra_group=group).exists())
        self.assertTrue(self.suggestions("items")[0]["already_added"])

        again = self.add("items", [self.latte["id"]]).json()
        self.assertEqual(again["created"]["items"], 0)
        self.assertEqual(again["skipped"]["items"], 1)
        self.assertEqual(MenuCategory.objects.filter(branch=self.branch).count(), 1)

    def test_language_and_default_price_and_many_branches(self):
        res = self.add("items", [self.latte["id"]], language="en", branch_ids=[str(self.other_branch.id)])
        self.assertEqual(res.json()["branches"], 2)
        for branch in (self.branch, self.other_branch):
            item = MenuItem.all_objects.get(branch=branch)
            self.assertEqual((item.name, item.description, str(item.price)), ("Latte", "Espresso and milk", "120000.00"))
            self.assertEqual(item.category.name, "Hot drinks")
            self.assertEqual(Extra.objects.filter(branch=branch, name="Oat").count(), 1)

    def test_hand_made_rows_with_the_same_name_are_reused(self):
        Tag.objects.create(branch=self.branch, name="گیاهی")
        res = self.add("tags", [self.veg["id"]]).json()
        self.assertEqual((res["created"]["tags"], res["skipped"]["tags"]), (0, 1))
        self.assertEqual(Tag.objects.filter(branch=self.branch).count(), 1)
        self.assertEqual(str(Tag.objects.get(branch=self.branch).source_catalog_id), self.veg["id"])

    def test_owner_cannot_add_to_someone_elses_branch_or_off_type_entries(self):
        _, stranger_tenant = make_tenant()
        stranger_branch = make_branch(stranger_tenant)
        res = self.add("items", [self.latte["id"]], branch_ids=[str(stranger_branch.id)])
        self.assertEqual(res.status_code, 403)
        self.assertFalse(MenuItem.all_objects.filter(branch=self.branch).exists())  # all or nothing
        self.assertEqual(self.add("items", [self.steak["id"]]).status_code, 400)

    def test_inactive_entries_are_hidden_and_refused(self):
        self.client.force_authenticate(self.root)
        self.client.patch(f"{ADMIN}/tags/{self.veg['id']}/", {"is_active": False}, format="json")
        self.assertEqual(self.suggestions("tags"), [])
        self.assertEqual(self.add("tags", [self.veg["id"]]).status_code, 400)
