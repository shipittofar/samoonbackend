"""A branch's own menu as CSV: check, import, update, export, template, access."""
import csv
import io
from decimal import Decimal

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from menu.models import MenuCategory, MenuItem, Tag
from menu.tests.test_tags import make_branch_for_user, make_category, make_item, make_user


def csv_file(text: str, *, encoding: str = "utf-8-sig") -> SimpleUploadedFile:
    return SimpleUploadedFile("menu.csv", text.encode(encoding), content_type="text/csv")


ITEMS = (
    "category,name,description,price,preparation_time,tags,available\n"
    "Mains,Pasta,Fresh pasta,\"120,000\",۱۵,Vegan|Spicy,1\n"
    "نوشیدنی گرم,لاته,,۸۵۰۰۰,,vegan,0\n"
)


class BranchMenuCsvTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner = make_user(suffix="owner")
        self.stranger = make_user(suffix="stranger")
        self.branch = make_branch_for_user(self.owner)
        self.other_branch = make_branch_for_user(self.stranger)
        self.mains = make_category(self.branch)  # "Mains"
        self.burger = make_item(self.branch, self.mains)  # "Burger", 20.00
        self.vegan = Tag.objects.create(branch=self.branch, name="Vegan")
        self.client.force_authenticate(self.owner)

    def url(self, kind, action, branch=None):
        return f"/api/menu/branches/{(branch or self.branch).id}/csv/{kind}/{action}/"

    def post(self, kind, text, branch=None, **data):
        body = {"file": csv_file(text), **data}
        return self.client.post(self.url(kind, "import", branch), body, format="multipart")

    def test_check_reports_rows_and_writes_nothing(self):
        res = self.post("items", ITEMS)
        self.assertEqual(res.status_code, 200, res.content)
        report = res.json()
        self.assertEqual(report["summary"], {"create": 2, "update": 0, "skip": 0, "error": 0,
                                             "new_categories": 1, "new_tags": 1})
        self.assertIn('new tag "Spicy"', report["rows"][0]["notes"])
        self.assertIn('new category "نوشیدنی گرم"', report["rows"][1]["notes"])
        self.assertFalse(MenuItem.objects.filter(name="Pasta").exists())

    def test_import_creates_items_categories_and_tags(self):
        res = self.post("items", ITEMS, dry_run="false")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["result"], {"created": 2, "updated": 0, "skipped": 0,
                                                "new_categories": 1, "new_tags": 1})
        pasta = MenuItem.objects.get(branch=self.branch, name="Pasta")
        self.assertEqual((pasta.category_id, pasta.price, pasta.preparation_time), (self.mains.id, Decimal("120000.00"), 15))
        self.assertEqual(sorted(t.name for t in pasta.tags.all()), ["Spicy", "Vegan"])
        latte = MenuItem.objects.get(branch=self.branch, name="لاته")
        self.assertEqual((latte.category.name, latte.price, latte.available), ("نوشیدنی گرم", Decimal("85000.00"), False))
        self.assertEqual([t.id for t in latte.tags.all()], [self.vegan.id])  # matched without case
        self.assertGreater(latte.category.sort_order, self.mains.sort_order)
        self.assertEqual(Tag.objects.filter(branch=self.branch).count(), 2)

    def test_existing_rows_are_skipped_by_default(self):
        res = self.post("items", "category,name,price\nmains,burger,99\n", dry_run="false")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["result"]["skipped"], 1)
        self.burger.refresh_from_db()
        self.assertEqual(self.burger.price, Decimal("20.00"))

    def test_update_changes_only_filled_cells(self):
        self.burger.description = "Beef"
        self.burger.save()
        self.burger.tags.set([self.vegan])
        res = self.post("items", "category,name,description,price,tags\nMains,Burger,,25.50,\n",
                        on_existing="update", dry_run="false")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["result"]["updated"], 1)
        self.burger.refresh_from_db()
        self.assertEqual((self.burger.price, self.burger.description), (Decimal("25.50"), "Beef"))
        self.assertEqual([t.id for t in self.burger.tags.all()], [self.vegan.id])

    def test_any_error_refuses_the_whole_file(self):
        text = (
            "category,name,price\n"
            "Mains,Soup,10\n"
            "Mains,Salad,\n"         # new item without price
            "Mains,Soup,12\n"        # twice in the file
            "Mains,Steak,abc\n"      # not a number
        )
        res = self.post("items", text, dry_run="false")
        self.assertEqual(res.status_code, 400, res.content)
        self.assertFalse(MenuItem.objects.filter(name__in=["Soup", "Salad", "Steak"]).exists())
        rows = self.post("items", text).json()["rows"]
        self.assertEqual([r["action"] for r in rows], ["create", "error", "error", "error"])

    def test_categories_and_tags(self):
        res = self.post("categories", "name,description,sort_order\nDrinks,Hot and cold,5\nmains,,\n", dry_run="false")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["result"], {"created": 1, "updated": 0, "skipped": 1, "new_categories": 0, "new_tags": 0})
        self.assertEqual(MenuCategory.objects.get(branch=self.branch, name="Drinks").sort_order, 5)

        res = self.post("tags", "name,icon,color,is_active\nHot,🌶,#e74c3c,1\nBad,,red,\n")
        self.assertEqual(res.json()["summary"]["error"], 1)
        res = self.post("tags", "name,icon,color,is_active\nHot,🌶,#e74c3c,1\nvegan,,#2ecc71,0\n",
                        on_existing="update", dry_run="false")
        self.assertEqual(res.status_code, 200, res.content)
        self.vegan.refresh_from_db()
        self.assertEqual((self.vegan.color, self.vegan.is_active), ("#2ecc71", False))
        self.assertTrue(Tag.objects.filter(branch=self.branch, name="Hot", icon="🌶").exists())

    def test_export_round_trips_and_template_has_columns(self):
        self.burger.tags.set([self.vegan])
        res = self.client.get(self.url("items", "export"))
        self.assertEqual(res.status_code, 200)
        rows = list(csv.DictReader(io.StringIO(res.content.decode("utf-8-sig"))))
        self.assertEqual(rows[0]["category"], "Mains")
        self.assertEqual((rows[0]["name"], rows[0]["price"], rows[0]["tags"]), ("Burger", "20.00", "Vegan"))
        res = self.post("items", res.content.decode("utf-8-sig"))
        self.assertEqual(res.json()["summary"]["skip"], 1)

        res = self.client.get(self.url("items", "export") + "?template=1")
        header = res.content.decode("utf-8-sig").splitlines()[0]
        self.assertTrue(header.startswith("category,name,description,price"))

    def test_other_branches_are_off_limits(self):
        self.assertEqual(self.post("items", ITEMS, branch=self.other_branch, dry_run="false").status_code, 403)
        self.assertEqual(self.client.get(self.url("items", "export", self.other_branch)).status_code, 403)
        self.assertFalse(MenuItem.objects.filter(branch=self.other_branch).exists())

    def test_unknown_kind_and_missing_columns(self):
        self.assertEqual(self.post("extras", ITEMS).status_code, 400)
        res = self.post("items", "name,price\nPasta,10\n")
        self.assertEqual(res.status_code, 400)
        self.assertIn("category", str(res.json()))
