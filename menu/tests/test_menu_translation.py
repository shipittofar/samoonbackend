"""Menu translations: public ?lang=, the translations table, AI translation runs,
and what menu scans now carry (printed translations, tags, missing items)."""
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from ai.engines import EngineError, EngineResult
from ai.models import AIProvider
from menu.api.serializers.response.item import MenuItemOutputSerializer
from menu.i18n import add_missing, language_code, set_translation, translated, use_language
from menu.models import Extra, ExtraGroup, MenuCategory, MenuItem, Tag
from menu.models.menu_translation import MenuTranslation
from menu.services.menu_import import billing
from menu.tests import test_menu_import as scan_tests
from menu.tests.test_tags import make_branch_for_user, make_category, make_item, make_user
from wallet import services as wallet


class I18nTests(TestCase):
    def test_language_codes(self):
        self.assertEqual(language_code("en-US"), "en")
        self.assertEqual(language_code("FA"), "fa")
        self.assertEqual(language_code("de"), "")
        self.assertEqual(language_code(None), "")

    def test_translated_falls_back_to_own_text(self):
        item = MenuItem(name="کباب", description="", translations={"en": {"name": "Kebab"}})
        self.assertEqual(translated(item, "name"), "کباب")
        with use_language("en"):
            self.assertEqual(translated(item, "name"), "Kebab")
            self.assertEqual(translated(item, "description"), "")
        with use_language("ar"):
            self.assertEqual(translated(item, "name"), "کباب")

    def test_set_and_add_translations(self):
        item = MenuItem(name="کباب", translations={"en": {"name": "Kebab"}})
        self.assertFalse(set_translation(item, "en", {"name": "Kebab"}))
        self.assertTrue(set_translation(item, "ar", {"name": " كباب ", "description": ""}))
        self.assertEqual(item.translations["ar"], {"name": "كباب"})
        self.assertTrue(set_translation(item, "ar", {"name": ""}))
        self.assertNotIn("ar", item.translations)
        self.assertFalse(add_missing(item, {"en": {"name": "Other"}}))
        self.assertTrue(add_missing(item, {"ar": {"name": "كباب"}, "de": {"name": "x"}}))
        self.assertEqual(set(item.translations), {"en", "ar"})


class _Base(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()
        self.owner = make_user(suffix="owner")
        self.branch = make_branch_for_user(self.owner)
        self.branch.country = "Iran"
        self.branch.language = "fa"
        self.branch.save()
        self.category = make_category(self.branch)
        self.category.translations = {"en": {"name": "Main dishes"}}
        self.category.save()
        self.item = make_item(self.branch, self.category, name="کباب")
        self.item.description = "با برنج"
        self.item.translations = {"en": {"name": "Kebab", "description": "With rice"}}
        self.item.save()
        self.client.force_authenticate(self.owner)


class PublicLanguageTests(_Base):
    def test_serializer_uses_the_active_language(self):
        self.assertEqual(MenuItemOutputSerializer(self.item).data["name"], "کباب")
        with use_language("en"):
            data = MenuItemOutputSerializer(self.item).data
        self.assertEqual((data["name"], data["description"]), ("Kebab", "With rice"))
        self.assertEqual(data["category"]["name"], "Main dishes")

    def test_public_list_follows_lang(self):
        url = f"/api/menu/items/branches/{self.branch.id}/"
        self.client.force_authenticate(None)
        own = self.client.get(url)
        self.assertEqual(own.status_code, 200, own.content)
        english = self.client.get(url, {"lang": "en"})
        names = lambda res: [row["name"] for row in res.json()["results"]]  # noqa: E731
        self.assertIn("کباب", names(own))
        self.assertIn("Kebab", names(english))
        # unknown language: own text
        self.assertIn("کباب", names(self.client.get(url, {"lang": "de"})))


class CategoryTranslationTests(_Base):
    def edit(self, **data):
        url = f"/api/menu/update-categories/{self.branch.id}/categories/{self.category.id}/"
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.patch(url, data, format="json")

    def test_console_reads_and_replaces_translations_the_public_does_not_get_them(self):
        console = f"/api/menu/console-menu/categories/{self.branch.id}/"
        rows = self.client.get(console).json()
        rows = rows["results"] if isinstance(rows, dict) else rows
        self.assertEqual(rows[0]["translations"], {"en": {"name": "Main dishes"}})
        res = self.edit(translations={"ar": {"name": " أطباق ", "description": ""}, "de": {"name": "x"}, "en": {"name": ""}})
        self.assertEqual((res.status_code, res.json()["translations"]), (200, {"ar": {"name": "أطباق"}}))
        public = f"/api/menu/categories/{self.branch.id}/"
        own = self.client.get(public).json()["results"][0]
        self.assertNotIn("translations", own)
        self.assertEqual(own["name"], self.category.name)
        self.assertEqual(self.client.get(public, {"lang": "ar"}).json()["results"][0]["name"], "أطباق")
        self.assertEqual(self.edit(translations="nope").status_code, 400)

    def test_other_edits_keep_translations_saved_elsewhere(self):
        self.client.get(f"/api/menu/categories/{self.branch.id}/{self.category.id}/")  # fills the cache
        with self.captureOnCommitCallbacks(execute=True):
            self.client.put(f"/api/menu/branches/{self.branch.id}/translations/", {"language": "ar", "entries": [
                {"kind": "category", "id": str(self.category.id), "name": "أطباق"}]}, format="json")
        shown = self.client.get(f"/api/menu/categories/{self.branch.id}/", {"lang": "ar"}).json()["results"][0]
        self.assertEqual(shown["name"], "أطباق")
        MenuCategory.objects.filter(pk=self.category.pk).update(description="changed behind the cache")
        self.assertEqual(self.edit(name="غذاها").status_code, 200)
        self.category.refresh_from_db()
        self.assertEqual(self.category.translations, {"en": {"name": "Main dishes"}, "ar": {"name": "أطباق"}})
        self.assertEqual((self.category.name, self.category.description), ("غذاها", "changed behind the cache"))

    def test_create_with_translations(self):
        res = self.client.post("/api/menu/categories/", {"branch_id": str(self.branch.id), "name": "نوشیدنی",
                                                         "translations": {"en": {"name": "Drinks"}}}, format="json")
        self.assertEqual((res.status_code, res.json()["translations"]), (201, {"en": {"name": "Drinks"}}))


class TranslationsTableTests(_Base):
    def url(self):
        return f"/api/menu/branches/{self.branch.id}/translations/"

    def test_lists_and_saves_entries(self):
        group = ExtraGroup.objects.create(branch=self.branch, name="سس")
        Extra.objects.create(branch=self.branch, group=group, name="سس سیر", price=0)
        Tag.objects.create(branch=self.branch, name="تند")
        res = self.client.get(self.url(), {"language": "en"})
        self.assertEqual(res.status_code, 200, res.content)
        data = res.json()
        kinds = [e["kind"] for e in data["entries"]]
        self.assertEqual(sorted(set(kinds)), ["category", "group", "item", "option", "tag"])
        self.assertEqual((data["total"], data["translated"]), (5, 2))
        item_row = next(e for e in data["entries"] if e["kind"] == "item")
        self.assertEqual(item_row["translation"], {"name": "Kebab", "description": "With rice"})
        self.assertEqual(item_row["parent"], self.category.name)

        tag = Tag.objects.get(branch=self.branch)
        res = self.client.put(self.url(), {"language": "en", "entries": [
            {"kind": "tag", "id": str(tag.id), "name": "Spicy", "description": ""},
            {"kind": "item", "id": str(self.item.id), "name": "", "description": ""},
        ]}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["saved"], 2)
        tag.refresh_from_db()
        self.item.refresh_from_db()
        self.assertEqual(tag.translations, {"en": {"name": "Spicy"}})
        self.assertNotIn("en", self.item.translations)

    def test_rejects_other_branches_and_languages(self):
        other = make_branch_for_user(make_user(suffix="x"))
        foreign = make_item(other, make_category(other))
        res = self.client.put(self.url(), {"language": "en", "entries": [
            {"kind": "item", "id": str(foreign.id), "name": "X"}]}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.client.get(self.url(), {"language": "de"}).status_code, 400)

    def test_strangers_cannot_read(self):
        self.client.force_authenticate(make_user(suffix="stranger"))
        self.assertEqual(self.client.get(self.url(), {"language": "en"}).status_code, 403)


class TextEngine:
    """Translates by prefixing "EN:"; class attributes steer it."""

    error: EngineError | None = None
    calls: list = []

    def __init__(self, provider):
        self.provider = provider

    def extract(self, *, images, instructions, schema, max_output_tokens=32000, text=""):
        import json

        TextEngine.calls.append(len(images))
        if TextEngine.error is not None:
            raise TextEngine.error
        rows = json.loads(text)
        return EngineResult(
            data={"entries": [{"key": r["key"], "name": f"EN:{r['name']}",
                               "description": f"EN:{r['description']}" if r["description"] else ""} for r in rows]},
            model="fake-text", usage={"input_tokens": 3, "output_tokens": 2},
        )


class TranslationRunTests(_Base):
    def setUp(self):
        super().setUp()
        TextEngine.error, TextEngine.calls = None, []
        self.patch = mock.patch.dict("ai.engines.ENGINES", {"anthropic": lambda: TextEngine})
        self.patch.start()
        provider = AIProvider(name="Claude", kind="anthropic", model="claude-opus-5-5", countries=["IR"])
        provider.set_api_key("sk-test-1234")
        provider.save()
        self.second = make_item(self.branch, self.category, name="جوجه")

    def tearDown(self):
        self.patch.stop()

    def runs(self):
        return f"/api/menu/branches/{self.branch.id}/translations/runs/"

    def start(self, **body):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.runs(), {"language": "en", **body}, format="json")

    def test_first_run_is_free_and_fills_a_draft(self):
        quote = self.client.get(f"{self.runs()}quote/", {"language": "en"}).json()
        self.assertEqual((quote["free"], quote["entries"]), (True, 1))  # only جوجه is missing
        res = self.start()
        self.assertEqual(res.status_code, 201, res.content)
        run = self.client.get(f"{self.runs()}{res.json()['id']}/").json()
        self.assertEqual(run["status"], "ready", run)
        self.assertEqual(TextEngine.calls, [0])
        self.assertEqual(run["draft"], [{"kind": "item", "id": str(self.second.id), "name": "EN:جوجه", "description": ""}])

        edited = [{**run["draft"][0], "name": "Chicken kebab"}]
        res = self.client.post(f"{self.runs()}{run['id']}/apply/", {"entries": edited}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["status"], "applied")
        self.second.refresh_from_db()
        self.assertEqual(self.second.translations["en"]["name"], "Chicken kebab")

    def test_all_entries_and_one_open_run_per_language(self):
        res = self.start(onlyMissing=False)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(MenuTranslation.objects.get().entries_count, 3)
        again = self.start()
        self.assertEqual(again.status_code, 409)

    def test_second_run_needs_a_price_and_credit(self):
        first = self.start()
        self.client.post(f"{self.runs()}{first.json()['id']}/discard/")
        res = self.start()
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["code"], "no_price")

        billing.save_settings({"translate_price": {"IRT": "100000"}}, actor=self.owner)
        res = self.start()
        self.assertEqual(res.status_code, 402)
        wallet.credit_business_topup(tenant=self.branch.tenant, user=self.owner, currency="IRT",
                                     amount=Decimal("150000"), reference="t-1")
        res = self.start()
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(wallet.credit_balance(self.branch.tenant, "IRT"), Decimal("50000"))

    def test_failed_run_is_refunded_and_free_again(self):
        billing.save_settings({"translate_free_runs": 0, "translate_price": {"IRT": "1000"}}, actor=self.owner)
        wallet.credit_business_topup(tenant=self.branch.tenant, user=self.owner, currency="IRT",
                                     amount=Decimal("1000"), reference="t-2")
        TextEngine.error = EngineError("bad_json", "nope", provider_side=False)
        res = self.start()
        self.assertEqual(res.status_code, 201, res.content)
        run = MenuTranslation.objects.get()
        self.assertEqual((run.status, run.error_code), ("failed", "bad_json"))
        self.assertTrue(run.refund_tx_id)
        self.assertEqual(wallet.credit_balance(self.branch.tenant, "IRT"), Decimal("1000"))

    def test_nothing_to_translate(self):
        self.second.translations = {"en": {"name": "Chicken"}}
        self.second.save()
        res = self.start()
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["code"], "nothing_to_translate")


SCAN_RESULT = {
    **scan_tests.RESULT,
    "categories": [
        {"name": "Mains", "description": "", "translations": [{"language": "fa", "name": "غذای اصلی", "description": ""}],
         "items": [
             {"name": "Pizza", "description": "Cheese", "price_text": "300,000", "sizes": [], "page": 1,
              "unclear": False, "tags": ["vegetarian", "made_up"],
              "translations": [{"language": "fa", "name": "پیتزا", "description": "پنیر"}]},
         ]},
    ],
}


class ScanPhase2Tests(TestCase):
    """The phase-1 scan setup (owner, branch in IR, Mains with Burger), without rerunning its tests."""

    setUp = scan_tests.MenuScanTests.setUp
    tearDown = scan_tests.MenuScanTests.tearDown
    base = scan_tests.MenuScanTests.base
    photos = scan_tests.MenuScanTests.photos
    scan = scan_tests.MenuScanTests.scan
    ready_draft = scan_tests.MenuScanTests.ready_draft

    def test_scan_carries_printed_translations_tags_and_missing_items(self):
        scan_tests.FakeEngine.result = SCAN_RESULT
        spicy = Tag.objects.create(branch=self.branch, name="تند")
        detail = self.ready_draft(1)
        draft = detail["draft"]
        pizza = draft["items"][0]
        self.assertEqual(pizza["translations"], {"fa": {"name": "پیتزا", "description": "پنیر"}})
        self.assertEqual(pizza["tags"], ["vegetarian"])
        self.assertEqual(draft["categories"][0]["translations"], {"fa": {"name": "غذای اصلی"}})
        keys = {o["key"] for o in draft["tag_options"]}
        self.assertIn(f"t{spicy.pk}", keys)
        self.assertNotIn("spicy", keys)  # the branch already has "تند"
        self.assertEqual([m["id"] for m in draft["missing"]], [str(self.burger.id)])
        self.assertFalse(draft["missing"][0]["hide"])

        draft["missing"][0]["hide"] = True
        pizza["tags"] = ["vegetarian", f"t{spicy.pk}"]
        res = self.client.patch(f"{self.base()}{detail['id']}/", {"draft": draft, "version": detail["draftVersion"]},
                                format="json")
        self.assertEqual(res.status_code, 200, res.content)
        saved = res.json()
        self.assertTrue(saved["draft"]["missing"][0]["hide"])
        res = self.client.post(f"{self.base()}{detail['id']}/apply/", {"version": saved["draftVersion"]}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        result = res.json()["applyResult"]
        self.assertEqual((result["hidden"], result["new_tags"]), (1, 1))

        pizza_row = MenuItem.objects.get(branch=self.branch, name="Pizza")
        self.assertEqual(pizza_row.translations, {"fa": {"name": "پیتزا", "description": "پنیر"}})
        # the branch language is English here, so the new standard tag is too
        self.assertEqual(sorted(t.name for t in pizza_row.tags.all()), sorted(["Vegetarian", "تند"]))
        vegetarian = Tag.objects.get(branch=self.branch, name="Vegetarian")
        self.assertEqual(vegetarian.translations["fa"], {"name": "گیاهی"})
        self.burger.refresh_from_db()
        self.assertFalse(self.burger.is_active)
        mains = MenuCategory.objects.get(pk=self.mains.pk)
        self.assertEqual(mains.translations, {"fa": {"name": "غذای اصلی"}})
