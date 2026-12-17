"""AI menu scans: reading, draft editing, apply, billing and access (fake AI engine)."""
import copy
import io
import uuid
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from ai.engines import EngineError, EngineResult
from ai.models import AIProvider
from menu.models import Extra, ExtraGroup, MenuCategory, MenuItem, MenuItemExtra, Tag
from menu.models.menu_import import MenuImport
from menu.services.menu_import import billing, reading
from menu.tests.test_tags import make_branch_for_user, make_category, make_item, make_user
from uploads.models import UploadAsset
from wallet import services as wallet
from wallet.models import AccountKind

RESULT = {
    "is_menu": True,
    "currency_text": "تومان",
    "price_unit_note": "",
    "categories": [
        {"name": "Mains", "description": "", "items": [
            {"name": "Burger", "description": "", "price_text": "250,000", "sizes": [], "page": 1, "unclear": False},
            {"name": "Pizza", "description": "Cheese", "price_text": "", "page": 1, "unclear": False,
             "sizes": [{"name": "Small", "price_text": "300,000"}, {"name": "Large", "price_text": "420,000"}]},
        ]},
        {"name": "نوشیدنی گرم", "description": "", "items": [
            {"name": "لاته", "description": "", "price_text": "۸۵ هزار", "sizes": [], "page": 2, "unclear": False},
            {"name": "چای", "description": "", "price_text": "", "sizes": [], "page": 2, "unclear": True},
        ]},
    ],
    "notes": [],
}


class FakeEngine:
    """Stands in for a provider; class attributes steer what it does."""

    result = RESULT
    error: EngineError | None = None
    calls: list = []

    def __init__(self, provider):
        self.provider = provider

    def extract(self, *, images, instructions, schema, max_output_tokens=32000):
        FakeEngine.calls.append((self.provider.name, len(images)))
        if FakeEngine.error is not None:
            raise FakeEngine.error
        return EngineResult(data=FakeEngine.result, model="fake-1", usage={"input_tokens": 10, "output_tokens": 5})


def fake_open(key):
    return io.BytesIO(b"image-bytes")


class MenuScanTests(TestCase):
    def setUp(self):
        cache.clear()
        FakeEngine.result, FakeEngine.error, FakeEngine.calls = RESULT, None, []
        self.patches = [
            mock.patch.dict("ai.engines.ENGINES", {"anthropic": lambda: FakeEngine}),
            mock.patch("uploads.object_store.open_object", fake_open),
        ]
        for p in self.patches:
            p.start()
        self.client = APIClient()
        self.owner = make_user(suffix="owner")
        self.stranger = make_user(suffix="stranger")
        self.branch = make_branch_for_user(self.owner)
        self.branch.country = "ایران"
        self.branch.save()
        self.mains = make_category(self.branch)
        self.burger = make_item(self.branch, self.mains)  # 20.00
        provider = AIProvider(name="Claude", kind="anthropic", model="claude-opus-5-5", countries=["IR"])
        provider.set_api_key("sk-test-1234")
        provider.save()
        self.provider = provider
        self.client.force_authenticate(self.owner)

    def tearDown(self):
        for p in self.patches:
            p.stop()

    # helpers

    def base(self, branch=None):
        return f"/api/menu/branches/{(branch or self.branch).id}/imports/"

    def photos(self, n=1, branch=None):
        branch = branch or self.branch
        ids = []
        for _ in range(n):
            asset_id = uuid.uuid4()
            UploadAsset.objects.create(
                id=asset_id, tenant_id=branch.tenant_id, created_by=self.owner, purpose="menu_scan",
                mime_type="image/jpeg", byte_size=100, storage_key=f"tenants/{branch.tenant_id}/{asset_id}.jpg",
                variant_keys={"optimized": f"tenants/{branch.tenant_id}/{asset_id}.optimized.webp"},
                status="ready", entity_type="branch", entity_id=str(branch.id),
                expires_at=timezone.now() + timedelta(hours=1),
            )
            ids.append(str(asset_id))
        return ids

    def scan(self, n=1):
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(self.base(), {"pages": self.photos(n)}, format="json")
        return res

    def ready_draft(self, n=2):
        res = self.scan(n)
        self.assertEqual(res.status_code, 201, res.content)
        detail = self.client.get(f"{self.base()}{res.json()['id']}/").json()
        self.assertEqual(detail["status"], "ready", detail)
        return detail

    def fix_tea(self, detail, **changes):
        draft = detail["draft"]
        for item in draft["items"]:
            if item["name"] == "چای":
                item.update(changes or {"include": False})
        res = self.client.patch(f"{self.base()}{detail['id']}/", {"draft": draft, "version": detail["draftVersion"]},
                                format="json")
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    # reading

    def test_country_code_comes_from_the_country_text(self):
        self.assertEqual(self.branch.country_code, "IR")

    def test_scan_reads_photos_into_a_draft(self):
        detail = self.ready_draft(2)
        self.assertEqual(FakeEngine.calls, [("Claude", 2)])
        items = {i["name"]: i for i in detail["draft"]["items"]}
        self.assertEqual(items["Burger"]["action"], "update_price")
        self.assertEqual(items["Burger"]["match"]["id"], str(self.burger.id))
        self.assertEqual(items["Burger"]["price"], "250000")
        self.assertEqual(items["Pizza"]["action"], "create")
        self.assertEqual([s["price"] for s in items["Pizza"]["sizes"]], ["300000", "420000"])
        self.assertEqual(items["لاته"]["price"], "85000")
        self.assertIn("no_price", items["چای"]["warnings"])
        self.assertIn("unclear", items["چای"]["warnings"])
        self.assertEqual(len(detail["pages"]), 2)
        row = MenuImport.objects.get(pk=detail["id"])
        self.assertEqual(row.free_pages_used, 2)
        self.assertEqual(row.provider_name, "Claude")
        self.assertTrue(UploadAsset.objects.filter(id__in=row.pages, status="attached").count() == 2)

    def test_only_providers_for_the_branch_country_are_used(self):
        self.provider.countries = ["AE"]
        self.provider.save()
        res = self.scan()
        self.assertEqual(res.status_code, 503, res.content)
        self.assertEqual(res.json()["code"], "no_provider")
        self.assertFalse(MenuImport.objects.exists())

    def test_falls_back_to_the_next_provider(self):
        self.provider.priority = 1
        self.provider.save()
        second = AIProvider(name="Backup", kind="anthropic", model="m", countries=["*"], priority=2)
        second.set_api_key("sk-2")
        second.save()
        calls = []

        class Flaky(FakeEngine):
            def extract(self, **kwargs):
                calls.append(self.provider.name)
                if self.provider.name == "Claude":
                    raise EngineError("provider_unreachable", "down")
                return super().extract(**kwargs)

        with mock.patch.dict("ai.engines.ENGINES", {"anthropic": lambda: Flaky}):
            detail = self.ready_draft(1)
        self.assertEqual(calls, ["Claude", "Backup"])
        self.assertEqual(MenuImport.objects.get(pk=detail["id"]).provider_name, "Backup")

    def test_not_a_menu_fails_and_counts_as_a_failure(self):
        FakeEngine.result = {**RESULT, "is_menu": False, "categories": []}
        res = self.scan()
        row = MenuImport.objects.get(pk=res.json()["id"])
        self.assertEqual((row.status, row.error_code), ("failed", "not_a_menu"))
        self.assertEqual(billing.failures_today(self.branch), 1)
        self.assertEqual(billing.free_left(self.branch), 2)  # free photos given back

    def test_provider_outage_is_not_counted_and_can_be_retried(self):
        FakeEngine.error = EngineError("provider_unreachable", "down")
        res = self.scan()
        row = MenuImport.objects.get(pk=res.json()["id"])
        self.assertEqual((row.status, row.error_code), ("failed", "provider_unavailable"))
        self.assertEqual(billing.failures_today(self.branch), 0)
        FakeEngine.error = None
        with self.captureOnCommitCallbacks(execute=True):
            retry = self.client.post(f"{self.base()}{row.id}/retry/")
        self.assertEqual(retry.status_code, 200, retry.content)
        row.refresh_from_db()
        self.assertEqual(row.status, "ready")

    # editing and applying

    def test_apply_writes_hidden_items_sizes_and_prices(self):
        detail = self.fix_tea(self.ready_draft(2))
        res = self.client.post(f"{self.base()}{detail['id']}/apply/", {"version": detail["draftVersion"]}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["applyResult"]["created"], 2)
        self.assertEqual(res.json()["applyResult"]["updated"], 1)
        self.burger.refresh_from_db()
        self.assertEqual(self.burger.price, Decimal("250000"))
        pizza = MenuItem.objects.get(branch=self.branch, name="Pizza")
        self.assertFalse(pizza.is_active)
        self.assertEqual(pizza.price, Decimal("300000"))
        self.assertEqual(pizza.category_id, self.mains.id)
        self.assertEqual(str(pizza.source_import_id), detail["id"])
        group = ExtraGroup.objects.get(branch=self.branch)
        self.assertEqual((group.name, group.selection_type, group.required), ("Size", "single", True))
        overrides = {link.extra.name: link.price_override for link in MenuItemExtra.objects.filter(item=pizza)}
        self.assertEqual(overrides, {"Small": Decimal("0"), "Large": Decimal("120000")})
        hot = MenuCategory.objects.get(branch=self.branch, name="نوشیدنی گرم")
        self.assertTrue(MenuItem.objects.filter(category=hot, name="لاته", price=Decimal("85000")).exists())
        self.assertFalse(MenuItem.objects.filter(name="چای").exists())
        self.assertEqual(billing.free_left(self.branch), 0)
        # Applying twice changes nothing.
        again = self.client.post(f"{self.base()}{detail['id']}/apply/", {"version": detail["draftVersion"]}, format="json")
        self.assertEqual(again.status_code, 200)
        self.assertEqual(MenuItem.objects.filter(name="Pizza").count(), 1)

    def test_apply_can_show_items_right_away(self):
        detail = self.fix_tea(self.ready_draft(1))
        self.client.post(f"{self.base()}{detail['id']}/apply/", {"version": detail["draftVersion"], "visible": True},
                         format="json")
        self.assertTrue(MenuItem.objects.get(name="Pizza").is_active)

    def test_hidden_items_keep_their_category_off_the_public_menu_until_shown(self):
        detail = self.fix_tea(self.ready_draft(2))
        self.client.post(f"{self.base()}{detail['id']}/apply/", {"version": detail["draftVersion"]}, format="json")
        public = lambda: [c["name"] for c in self.client.get(  # noqa: E731
            f"/api/menu/categories/{self.branch.id}/?page=1&page_size=100").json()["results"]]
        console = [c.name for c in MenuCategory.objects.filter(branch=self.branch)]
        self.assertIn("نوشیدنی گرم", console)
        self.assertNotIn("نوشیدنی گرم", public())
        # A hidden item the owner made by hand is not touched.
        own = MenuItem.objects.create(branch=self.branch, category=self.mains, name="Secret", price=1, is_active=False)
        url = f"{self.base()}hidden/"
        self.assertEqual(self.client.get(url).json()["count"], 2)
        self.assertEqual(self.client.get(url, {"import": detail["id"]}).json()["count"], 2)
        self.assertEqual(self.client.get(url, {"import": "nope"}).status_code, 400)
        res = self.client.post(url, {"import": detail["id"]}, format="json")
        self.assertEqual((res.status_code, res.json()), (200, {"shown": 2}))
        self.assertIn("نوشیدنی گرم", public())
        self.assertTrue(MenuItem.objects.get(name="لاته").is_active)
        own.refresh_from_db()
        self.assertFalse(own.is_active)
        self.assertEqual(self.client.get(url).json()["count"], 0)

    def test_notes_come_in_the_readers_languages(self):
        note = {"fa": "قیمت چای خوانا نیست", "en": "The tea price is unreadable", "ar": "سعر الشاي غير مقروء", "x": "no"}
        FakeEngine.result = {**RESULT, "notes": [note, "plain text", {"fa": ""}, 5]}
        draft = self.ready_draft(1)["draft"]
        note.pop("x")
        self.assertEqual(draft["notes"], [note, "plain text"])

    def test_ingredients_are_read_saved_searched_and_filtered(self):
        result = copy.deepcopy(RESULT)
        printed = {"Pizza": ["گوشت", "پنير", "پنیر", " ", 5], "Burger": ["گوشت، کاهو"]}
        for category in result["categories"]:
            for item in category["items"]:
                if item["name"] in printed:
                    item["ingredients"] = printed[item["name"]]
        FakeEngine.result = result
        detail = self.fix_tea(self.ready_draft(1))
        items = {i["name"]: i for i in detail["draft"]["items"]}
        self.assertEqual(items["Pizza"]["ingredients"], ["گوشت", "پنیر"])
        self.assertEqual(items["لاته"]["ingredients"], [])
        self.client.post(f"{self.base()}{detail['id']}/apply/", {"version": detail["draftVersion"], "visible": True},
                         format="json")
        self.burger.refresh_from_db()
        self.assertEqual(self.burger.ingredients, ["گوشت", "کاهو"])

        def names(**params):
            res = self.client.get(f"/api/menu/items/branches/{self.branch.id}/", params)
            return sorted(i["name"] for i in res.json()["results"])
        self.assertEqual(names(search="پنير"), ["Pizza"])  # Arabic letter in the search
        self.assertEqual(names(ingredients="گوشت"), ["Burger", "Pizza"])
        self.assertEqual(names(ingredients="گوشت,پنیر"), ["Pizza"])
        tag = Tag.objects.create(branch=self.branch, name="New")
        MenuItem.objects.get(name="Pizza").tags.add(tag)
        self.assertEqual(names(search="پنیر", tags=tag.id), ["Pizza"])
        self.assertEqual(names(ingredients="کاهو", tags=tag.id), [])
        found = self.client.get(f"/api/menu/branches/{self.branch.id}/available-ingredients/").json()
        self.assertEqual(found[0], {"name": "گوشت", "count": 2})
        self.assertEqual({f["name"] for f in found}, {"گوشت", "پنیر", "کاهو"})

    def test_a_rescan_adds_ingredients_but_never_replaces_them(self):
        def draft_for(own):
            self.burger.price, self.burger.ingredients = Decimal("250000"), own
            self.burger.save()
            result = {**RESULT, "categories": [{"name": "Mains", "description": "", "items": [
                {"name": "Burger", "description": "", "price_text": "250,000", "sizes": [], "page": 1,
                 "ingredients": ["Beef"]}]}]}
            return reading.build_draft(branch=self.branch, result=result, currency="IRT", pages_count=1)["items"][0]
        self.assertEqual(draft_for([])["action"], "update_price")
        self.assertEqual(draft_for(["Lamb"])["action"], "skip")

    def test_owner_edits_ingredients_by_hand(self):
        url = f"/api/menu/items/{self.burger.id}/?branch_id={self.branch.id}"
        res = self.client.patch(url, {"ingredients": '["Beef", "Cheese, Onion"]'}, format="multipart")
        self.assertEqual((res.status_code, res.json()["ingredients"]), (200, ["Beef", "Cheese", "Onion"]))
        self.client.patch(url, {"name": "Burger 2"}, format="multipart")
        self.burger.refresh_from_db()
        self.assertEqual(self.burger.ingredients, ["Beef", "Cheese", "Onion"])
        res = self.client.patch(url, {"ingredients": []}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.burger.refresh_from_db()
        self.assertEqual(self.burger.ingredients, [])

    def test_incomplete_items_block_apply(self):
        detail = self.ready_draft(1)
        res = self.client.post(f"{self.base()}{detail['id']}/apply/", {"version": detail["draftVersion"]}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["problems"][0]["codes"], ["no_price"])
        self.assertFalse(MenuItem.objects.filter(name="Pizza").exists())

    def test_edit_needs_the_current_version(self):
        detail = self.ready_draft(1)
        self.fix_tea(detail, price="۴۰,۰۰۰")
        stale = self.client.patch(f"{self.base()}{detail['id']}/", {"draft": detail["draft"], "version": detail["draftVersion"]},
                                  format="json")
        self.assertEqual(stale.status_code, 409)

    def test_edited_price_and_rename_follow_the_menu(self):
        detail = self.ready_draft(1)
        draft = detail["draft"]
        for item in draft["items"]:
            if item["name"] == "Burger":
                item["price"] = "20"  # same as the menu → nothing to update
            if item["name"] == "چای":
                item["price"] = "40,000"
        res = self.client.patch(f"{self.base()}{detail['id']}/", {"draft": draft, "version": 1}, format="json").json()
        items = {i["name"]: i for i in res["draft"]["items"]}
        self.assertEqual(items["Burger"]["action"], "skip")
        self.assertEqual(items["چای"]["price"], "40000")
        self.assertNotIn("no_price", items["چای"]["warnings"])

    # limits and billing

    def test_at_most_three_open_drafts(self):
        billing.save_settings({"free_images": 10}, actor=None)
        for _ in range(3):
            self.assertEqual(self.scan().status_code, 201)
        res = self.scan()
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["code"], "too_many_open")

    def test_photos_beyond_the_free_ones_need_credit(self):
        billing.save_settings({"price_per_image": {"IRT": "50000"}}, actor=None)
        res = self.scan(3)  # 2 free + 1 paid, no credit
        self.assertEqual(res.status_code, 402, res.content)
        self.assertEqual(res.json()["code"], "credit_too_low")
        self.top_up("100000")
        detail = self.fix_tea(self.ready_draft(3))
        res = self.client.post(f"{self.base()}{detail['id']}/apply/", {"version": detail["draftVersion"]}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(wallet.credit_balance(self.branch.tenant, "IRT"), Decimal("50000"))

    def test_without_a_price_paid_scans_are_unavailable(self):
        self.assertEqual(self.scan(2).status_code, 201)
        res = self.scan(1)
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["code"], "no_price")

    def test_after_five_failures_a_day_scans_are_paid_up_front(self):
        billing.save_settings({"price_per_image": {"IRT": "50000"}}, actor=None)
        FakeEngine.result = {**RESULT, "is_menu": False}
        for _ in range(5):
            self.scan()
        self.assertEqual(billing.failures_today(self.branch), 5)
        self.assertEqual(self.scan().status_code, 402)  # prepaid, no credit
        self.top_up("50000")
        FakeEngine.result = RESULT
        row = MenuImport.objects.get(pk=self.scan().json()["id"])
        self.assertTrue(row.prepaid)
        self.assertEqual((row.free_pages_used, row.paid_pages), (0, 1))
        self.assertEqual(wallet.credit_balance(self.branch.tenant, "IRT"), Decimal("0"))

    def test_prepaid_scan_is_refunded_when_the_platform_fails(self):
        billing.save_settings({"price_per_image": {"IRT": "50000"}, "daily_failures": 0}, actor=None)
        self.top_up("50000")
        FakeEngine.error = EngineError("provider_unreachable", "down")
        row = MenuImport.objects.get(pk=self.scan().json()["id"])
        self.assertTrue(row.refund_tx_id)
        self.assertEqual(wallet.credit_balance(self.branch.tenant, "IRT"), Decimal("50000"))

    def test_discarding_counts_as_a_failure_and_frees_the_photos(self):
        detail = self.ready_draft(2)
        res = self.client.post(f"{self.base()}{detail['id']}/discard/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(billing.failures_today(self.branch), 1)
        self.assertEqual(billing.free_left(self.branch), 2)

    def test_closed_scans_hidden_from_owners_unless_history_is_on(self):
        detail = self.ready_draft(1)
        self.client.post(f"{self.base()}{detail['id']}/discard/")
        MenuImport.objects.filter(pk=detail["id"]).update(closed_at=timezone.now() - timedelta(days=3))
        self.assertEqual(self.client.get(self.base()).json()["results"], [])
        billing.save_settings({"history_overrides": {str(self.branch.tenant_id): True}}, actor=None)
        self.assertEqual(len(self.client.get(self.base()).json()["results"]), 1)

    def top_up(self, amount):
        wallet.credit_business_topup(tenant=self.branch.tenant, user=self.owner, currency="IRT", amount=amount,
                                     reference=uuid.uuid4().hex)

    # access

    def test_strangers_cannot_scan_or_read(self):
        detail = self.ready_draft(1)
        self.client.force_authenticate(self.stranger)
        self.assertEqual(self.client.get(f"{self.base()}{detail['id']}/").status_code, 403)
        self.assertEqual(self.client.post(self.base(), {"pages": []}, format="json").status_code, 403)

    def test_photos_of_another_branch_are_refused(self):
        other = make_branch_for_user(self.stranger)
        res = self.client.post(self.base(), {"pages": self.photos(1, branch=other)}, format="json")
        self.assertEqual(res.status_code, 400)


class ServiceCreditTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner = make_user(suffix="owner")
        self.staff = make_user(suffix="staff")
        self.branch = make_branch_for_user(self.owner)
        self.tenant = self.branch.tenant
        self.url = f"/api/settlement/tenants/{self.tenant.id}/credit/"

    def test_owner_moves_income_into_credit(self):
        income = wallet.business_account(self.tenant, "IRT")
        income.balance = Decimal("300000")
        income.save()
        self.client.force_authenticate(self.owner)
        res = self.client.post(f"{self.url}transfer/", {"amount": "200000", "currency": "IRT", "requestId": "r1"},
                               format="json")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(res.json()["credit"], "200000")
        again = self.client.post(f"{self.url}transfer/", {"amount": "200000", "currency": "IRT", "requestId": "r1"},
                                 format="json")
        self.assertEqual(again.json()["credit"], "200000")  # same request id: moved once
        too_much = self.client.post(f"{self.url}transfer/", {"amount": "200000", "currency": "IRT"}, format="json")
        self.assertEqual(too_much.status_code, 400)  # wallet_insufficient_funds
        balances = self.client.get(self.url).json()["balances"]
        self.assertEqual(balances[0], {"currency": "IRT", "credit": "200000", "available": "100000"})

    def test_staff_without_billing_access_are_refused(self):
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_billing_permission_is_owner_only_by_default(self):
        from access.constants.rbac_seed import ROLE_PERMISSIONS

        self.assertIn("billing.manage", ROLE_PERMISSIONS["owner"])
        self.assertNotIn("billing.manage", ROLE_PERMISSIONS["admin"])
        self.assertEqual(wallet.business_account(self.tenant, "IRT", AccountKind.BUSINESS_CREDIT).allow_negative, False)


class ReadingTests(TestCase):
    def test_prices(self):
        cases = {"۱۲۰ هزار": "120000", "120,000": "120000", "12,50": "12.50", "45k": "45000", "": None, "—": None}
        for text, expected in cases.items():
            value, _ = reading.parse_price(text)
            self.assertEqual(None if value is None else format(value.normalize(), "f"),
                             None if expected is None else format(Decimal(expected).normalize(), "f"), text)

    def test_prices_in_thousands_and_rial(self):
        branch = make_branch_for_user(make_user())
        small = {**RESULT, "currency_text": "", "categories": [{"name": "A", "description": "", "items": [
            {"name": "X", "description": "", "price_text": "120", "sizes": [], "page": 1, "unclear": False}]}]}
        draft = reading.build_draft(branch=branch, result=small, currency="IRT", pages_count=1)
        self.assertEqual(draft["items"][0]["price"], "120000")
        self.assertIn("assumed_thousands", draft["notices"])
        rial = {**small, "currency_text": "ریال", "categories": [{"name": "A", "description": "", "items": [
            {"name": "X", "description": "", "price_text": "1,200,000", "sizes": [], "page": 1, "unclear": False}]}]}
        draft = reading.build_draft(branch=branch, result=rial, currency="IRT", pages_count=1)
        self.assertEqual(draft["items"][0]["price"], "120000")
        self.assertIn("converted_from_rial", draft["notices"])

    def test_names_match_across_letter_forms(self):
        self.assertEqual(reading.name_key("چاي  ماسالا"), reading.name_key("چای‌ماسالا"))
