"""Menu library CSV: check, import, export, template."""
import csv
import io

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient

from access.tests.helpers import make_user
from menu.models import CatalogCategory, CatalogExtraGroup, CatalogItem, CatalogTag

URL = "/api/superadmin/catalog"


def csv_file(text: str, *, encoding: str = "utf-8-sig") -> SimpleUploadedFile:
    return SimpleUploadedFile("library.csv", text.encode(encoding), content_type="text/csv")


ITEMS = (
    "category,name,name_en,description,suggested_price,preparation_time,tags,extra_groups,business_types\n"
    "نوشیدنی گرم,لاته,Latte,اسپرسو و شیر,\"120,000\",۵,گیاهی|تند,نوع شیر,cafe\n"
    "دسر,چیزکیک,Cheesecake,,150000,,,,\n"
)


class CatalogCsvTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.root = make_user(is_superuser=True, is_staff=True)
        self.client.force_authenticate(self.root)
        self.hot = CatalogCategory.objects.create(name="نوشیدنی گرم", translations={"en": {"name": "Hot drinks"}})
        CatalogTag.objects.create(name="گیاهی")
        CatalogExtraGroup.objects.create(name="نوع شیر", extras=[{"name": "جو", "price": "0"}])

    def post(self, kind, text, **extra):
        body = {"file": csv_file(text, **{k: v for k, v in extra.items() if k == "encoding"})}
        body.update({k: v for k, v in extra.items() if k != "encoding"})
        return self.client.post(f"{URL}/{kind}/import/", body, format="multipart")

    def test_check_reports_every_row_and_writes_nothing(self):
        res = self.post("items", ITEMS)
        self.assertEqual(res.status_code, 200, res.content)
        report = res.json()
        self.assertEqual(report["summary"], {"create": 2, "update": 0, "skip": 0, "error": 0, "new_categories": 1, "new_tags": 1})
        self.assertIn('new category "دسر"', report["rows"][1]["notes"])
        self.assertIn('new tag "تند"', report["rows"][0]["notes"])
        self.assertFalse(CatalogItem.objects.exists())

    def test_import_creates_items_with_categories_tags_and_groups(self):
        res = self.post("items", ITEMS, dry_run="false")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["result"], {"created": 2, "updated": 0, "skipped": 0, "new_categories": 1, "new_tags": 1})
        latte = CatalogItem.objects.get(name="لاته")
        self.assertEqual((latte.category_id, str(latte.suggested_price), latte.preparation_time), (self.hot.id, "120000.00", 5))
        self.assertEqual(latte.translations, {"en": {"name": "Latte"}})
        self.assertEqual(sorted(t.name for t in latte.tags.all()), ["تند", "گیاهی"])
        self.assertEqual([g.name for g in latte.extra_groups.all()], ["نوع شیر"])
        self.assertEqual(latte.business_types, ["cafe"])
        self.assertEqual(CatalogItem.objects.get(name="چیزکیک").category.name, "دسر")

    def test_existing_rows_are_skipped_or_updated_matching_any_language(self):
        self.post("items", ITEMS, dry_run="false")
        again = "category,name,suggested_price\nHot drinks,Latte,99000\n"  # English names of existing entries
        skipped = self.post("items", again, dry_run="false").json()
        self.assertEqual(skipped["result"]["skipped"], 1)
        self.assertEqual(str(CatalogItem.objects.get(name="لاته").suggested_price), "120000.00")
        updated = self.post("items", "category,name,name_en,suggested_price\nHot drinks,لاته,Latte,99000\n",
                            dry_run="false", on_existing="update").json()
        self.assertEqual(updated["result"]["updated"], 1)
        self.assertEqual(str(CatalogItem.objects.get(name="لاته").suggested_price), "99000.00")
        self.assertEqual(CatalogItem.objects.count(), 2)

    def test_any_error_refuses_the_whole_file(self):
        bad = (
            "category,name,suggested_price,extra_groups,business_types\n"
            "نوشیدنی گرم,موکا,abc,,\n"
            ",بدون دسته,1,,\n"
            "نوشیدنی گرم,آیس,1,ناموجود,spaceship\n"
            "نوشیدنی گرم,خوب,1,,\n"
            "نوشیدنی گرم,خوب,2,,\n"
        )
        report = self.post("items", bad).json()
        errors = {r["line"]: r["errors"] for r in report["rows"] if r["errors"]}
        self.assertIn("suggested_price", errors[2][0])
        self.assertIn("category is required.", errors[3])
        self.assertTrue(any("ناموجود" in e for e in errors[4]) and any("spaceship" in e for e in errors[4]))
        self.assertIn("row 5", errors[6][0])
        res = self.post("items", bad, dry_run="false")
        self.assertEqual(res.status_code, 400)
        self.assertFalse(CatalogItem.objects.exists())

    def test_excel_files_semicolons_and_windows_encoding(self):
        semi = "name;name_en;icon;color\nتند;Spicy;🌶;#e74c3c\n"
        res = self.post("tags", semi, dry_run="false")
        self.assertEqual(res.json()["result"]["created"], 1)
        cp = "name,name_en\nسرد,Cold\n"
        res = self.post("categories", cp, encoding="cp1256", dry_run="false")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(CatalogCategory.objects.filter(name="سرد").exists())

    def test_file_level_problems(self):
        self.assertEqual(self.post("items", "name\nلاته\n").status_code, 400)  # no category column
        self.assertEqual(self.post("items", "category,name\n").status_code, 400)  # no rows
        self.assertEqual(self.post("extra-groups", "name\nx\n").status_code, 400)
        res = self.post("tags", "name,color\nx,red\n").json()
        self.assertEqual(res["summary"]["error"], 1)

    def test_export_round_trips_and_template_has_examples(self):
        self.post("items", ITEMS, dry_run="false")
        exported = self.client.get(f"{URL}/items/export/")
        self.assertEqual(exported.status_code, 200)
        self.assertIn("attachment", exported["Content-Disposition"])
        text = exported.content.decode("utf-8-sig")
        rows = list(csv.DictReader(io.StringIO(text)))
        latte = next(r for r in rows if r["name"] == "لاته")
        self.assertEqual((latte["category"], latte["name_en"], latte["extra_groups"]), ("نوشیدنی گرم", "Latte", "نوع شیر"))
        self.assertEqual(set(latte["tags"].split("|")), {"گیاهی", "تند"})
        again = self.post("items", text, dry_run="false").json()
        self.assertEqual(again["result"]["skipped"], 2)  # exporting then importing changes nothing
        template = self.client.get(f"{URL}/items/export/", {"template": "1"}).content.decode("utf-8-sig")
        self.assertTrue(template.startswith("category,name,name_en"))
        self.assertIn("لاته", template)

    def test_only_superusers(self):
        self.client.force_authenticate(make_user())
        self.assertEqual(self.post("items", ITEMS).status_code, 403)
        self.assertEqual(self.client.get(f"{URL}/items/export/").status_code, 403)
