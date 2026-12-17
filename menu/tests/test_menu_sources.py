"""Menu scan phase 3: PDF, Excel, pasted text, links, voice, and dish pictures (fake AI engine and storage)."""
import io
import socket
import uuid
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from ai.engines import EngineError, EngineResult, Transcript
from ai.models import AIProvider
from menu.models import MenuItem
from menu.models.catalog import CatalogCategory, CatalogItem, MenuPicture
from menu.models.menu_import import MenuImport
from menu.services.menu_import import billing, reading, sources
from menu.tests.test_tags import make_branch_for_user, make_category, make_item, make_user
from uploads.models import UploadAsset

RESULT = {
    "is_menu": True,
    "currency_text": "تومان",
    "price_unit_note": "",
    "categories": [
        {"name": "Mains", "description": "", "translations": [], "items": [
            {"name": "Burger", "description": "", "price_text": "250,000", "sizes": [], "page": 1, "unclear": False,
             "translations": [], "tags": [], "picture_box": [100, 100, 500, 500]},
            {"name": "Pizza", "description": "", "price_text": "300,000", "sizes": [], "page": 1, "unclear": False,
             "translations": [], "tags": [], "picture_box": []},
        ]},
    ],
    "notes": [],
}


class TextEngine:
    """A provider that reads images or text, and (as OpenAI-compatible) hears voice."""

    result = RESULT
    calls: list = []
    heard = Transcript(text="Burger two hundred fifty thousand. Pizza three hundred thousand.", seconds=50)

    def __init__(self, provider):
        self.provider = provider

    def extract(self, *, images, instructions, schema, max_output_tokens=32000, text=""):
        TextEngine.calls.append({"images": len(images), "text": text, "instructions": instructions, "schema": schema})
        return EngineResult(data=TextEngine.result, model="fake-1", usage={})

    def can_transcribe(self):
        return self.provider.kind == "openai_compatible"

    def transcribe(self, *, audio, media_type, filename, language=""):
        if not self.can_transcribe():
            raise EngineError("unsupported", "no")
        TextEngine.calls.append({"transcribe": filename, "language": language})
        return TextEngine.heard


STORE: dict[str, bytes] = {}


def fake_open(key):
    return io.BytesIO(STORE.get(key, b"image-bytes"))


def fake_save(key, content, content_type=None, *, public=False):
    content.seek(0)
    STORE[key] = content.read()
    return key


def png(width=600, height=800) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (200, 120, 40)).save(buffer, format="PNG")
    return buffer.getvalue()


def make_pdf(pages=2) -> bytes:
    import pypdfium2 as pdfium

    document = pdfium.PdfDocument.new()
    for _ in range(pages):
        document.new_page(300, 400)
    buffer = io.BytesIO()
    document.save(buffer)
    document.close()
    return buffer.getvalue()


def make_xlsx() -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    sheet.title = "Menu"
    sheet.append(["Item", "Price"])
    sheet.append(["Burger", 250000])
    sheet.append([None, None])
    sheet.append(["Pizza", 300000])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


class SourceUnitTests(SimpleTestCase):
    def test_file_kinds_are_told_by_their_bytes(self):
        self.assertTrue(sources.looks_like("pdf", make_pdf(1)))
        self.assertTrue(sources.looks_like("excel", make_xlsx()))
        self.assertFalse(sources.looks_like("pdf", make_xlsx()))
        self.assertTrue(sources.looks_like("voice", b"\x1aE\xdf\xa3" + b"0" * 20))
        self.assertTrue(sources.looks_like("voice", b"OggS" + b"0" * 20))
        self.assertTrue(sources.looks_like("voice", b"\x00\x00\x00\x18ftypM4A " + b"0" * 8))
        self.assertFalse(sources.looks_like("voice", b"%PDF-1.7"))

    def test_pdf_pages_are_counted_and_rendered(self):
        data = make_pdf(3)
        self.assertEqual(sources.pdf_page_count(data), 3)
        pages = sources.render_pdf(data, max_pages=2)
        self.assertEqual(len(pages), 2)
        self.assertEqual(Image.open(io.BytesIO(pages[0])).format, "JPEG")
        with self.assertRaises(sources.SourceError):
            sources.pdf_page_count(b"%PDF-1.7 broken")

    def test_excel_rows_become_lines(self):
        text = sources.excel_text(make_xlsx())
        self.assertEqual(text.splitlines(), ["## Menu", "Item | Price", "Burger | 250000", "Pizza | 300000"])
        with self.assertRaises(sources.SourceError):
            sources.excel_text(b"PK\x03\x04 not a workbook")
        with mock.patch.object(sources, "MAX_UNZIPPED", 100), self.assertRaises(sources.SourceError):
            sources.excel_text(make_xlsx())

    def test_pasted_text_is_cleaned_and_limited(self):
        self.assertEqual(sources.clean_text("a\r\n\r\n\r\n\r\nb\x00c  d"), "a\n\nbc d")
        self.assertEqual(len(sources.clean_text("x" * 50 + "\n" + "y" * 40_000)), sources.MAX_TEXT)

    def test_links_are_checked(self):
        blocked = ["snappfood.ir"]
        self.assertEqual(sources.check_url("cafe.example/menu", blocked=blocked), "https://cafe.example/menu")
        for bad, code in [("ftp://cafe.example", "link_invalid"), ("http://127.0.0.1/", "link_invalid"),
                          ("https://user:pw@cafe.example", "link_invalid"), ("https://cafe.example:8080/", "link_invalid"),
                          ("https://localhost/", "link_invalid"), ("https://m.snappfood.ir/x", "link_blocked")]:
            with self.assertRaises(sources.SourceError) as ctx:
                sources.check_url(bad, blocked=blocked)
            self.assertEqual(ctx.exception.code, code, bad)

    def test_private_addresses_are_never_fetched(self):
        with mock.patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]):
            with self.assertRaises(sources.SourceError) as ctx:
                sources.fetch_page("https://cafe.example/menu", blocked=[])
        self.assertEqual(ctx.exception.code, "link_blocked")

    def test_page_text_skips_scripts(self):
        html = "<html><head><title>Cafe</title><script>evil()</script></head><body><p>Latte 90</p>" \
               "<div>Tea<span>40</span></div><style>p{}</style></body></html>"
        text = sources.clean_text(sources.html_text(html))
        self.assertIn("Cafe", text)
        self.assertIn("Latte 90", text)
        self.assertNotIn("evil", text)

    def test_picture_boxes_are_checked(self):
        self.assertEqual(reading.picture_box([100, 100, 400, 500]), [100, 100, 400, 500])
        self.assertIsNone(reading.picture_box([]))
        self.assertIsNone(reading.picture_box([0, 0, 10, 10]))       # too small
        self.assertIsNone(reading.picture_box([0, 0, 1000, 1000]))   # the whole page
        self.assertEqual(reading.picture_box([-5, 0, 2000, 300]), [0, 0, 1000, 300])  # clipped to the page
        self.assertNotIn("picture_box", str(reading.schema_for([], pictures=False)))
        self.assertIn("picture_box", str(reading.schema_for([], pictures=True)))

    def test_text_sources_get_their_own_wording(self):
        text = reading.instructions_for([], source="voice")
        self.assertIn("transcript", text)
        self.assertIn('"page": always 1', text)
        self.assertNotIn("picture_box", text)
        self.assertIn("picture_box", reading.instructions_for([], source="photos", pictures=True))


class SourceScanTests(TestCase):
    def setUp(self):
        cache.clear()
        STORE.clear()
        TextEngine.result, TextEngine.calls = RESULT, []
        TextEngine.heard = Transcript(text="Burger two hundred fifty thousand. Pizza three hundred thousand.", seconds=50)
        self.patches = [
            mock.patch.dict("ai.engines.ENGINES", {"anthropic": lambda: TextEngine,
                                                   "openai_compatible": lambda: TextEngine}),
            mock.patch("uploads.object_store.open_object", fake_open),
            mock.patch("uploads.object_store.save_bytes", fake_save),
            mock.patch("uploads.services.copy.open_object", fake_open),
            mock.patch("uploads.services.copy.save_bytes", fake_save),
        ]
        for p in self.patches:
            p.start()
        self.client = APIClient()
        self.owner = make_user(suffix="owner")
        self.branch = make_branch_for_user(self.owner)
        self.branch.country = "ایران"
        self.branch.save()
        self.mains = make_category(self.branch)
        self.burger = make_item(self.branch, self.mains)
        provider = AIProvider(name="Claude", kind="anthropic", model="claude-opus-5-5", countries=["IR"])
        provider.set_api_key("sk-test-1234")
        provider.save()
        self.client.force_authenticate(self.owner)

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def base(self):
        return f"/api/menu/branches/{self.branch.id}/imports/"

    def file(self, data: bytes, *, mime: str, name: str, purpose="menu_source") -> str:
        asset_id = uuid.uuid4()
        key = f"tenants/{self.branch.tenant_id}/{asset_id}/{name}"
        STORE[key] = data
        UploadAsset.objects.create(
            id=asset_id, tenant_id=self.branch.tenant_id, created_by=self.owner, purpose=purpose,
            mime_type=mime, byte_size=len(data), storage_key=key, original_filename=name,
            status="ready", entity_type="branch", entity_id=str(self.branch.id),
            expires_at=timezone.now() + timedelta(hours=1),
        )
        return str(asset_id)

    def start(self, body: dict):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.base(), body, format="json")

    def detail(self, res):
        self.assertEqual(res.status_code, 201, res.content)
        return self.client.get(f"{self.base()}{res.json()['id']}/").json()

    def transcriber(self):
        provider = AIProvider(name="Whisper", kind="openai_compatible", model="gpt-x", base_url="https://api.example/v1",
                              countries=["IR"], options={"transcribe_model": "whisper-1"}, priority=200)
        provider.set_api_key("sk-test-5678")
        provider.save()
        return provider

    # text, link, Excel

    def test_pasted_text_is_read_into_a_draft(self):
        detail = self.detail(self.start({"source": "text", "text": "Burger 250,000\nPizza 300,000"}))
        self.assertEqual(detail["status"], "ready", detail)
        self.assertEqual(detail["source"], "text")
        self.assertEqual(detail["pagesCount"], 1)
        self.assertEqual(detail["sourceText"], "Burger 250,000\nPizza 300,000")
        call = TextEngine.calls[-1]
        self.assertEqual(call["images"], 0)
        self.assertIn("<<<MENU", call["text"])
        self.assertIn("pasted in as text", call["instructions"])
        self.assertNotIn("picture_box", str(call["schema"]))
        self.assertEqual({i["name"] for i in detail["draft"]["items"]}, {"Burger", "Pizza"})
        self.assertEqual(self.start({"source": "text", "text": "hi"}).status_code, 400)

    def test_a_link_needs_the_owner_to_say_it_is_their_page(self):
        res = self.start({"source": "link", "url": "https://cafe.example/menu"})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["code"], "own_page")
        res = self.start({"source": "link", "url": "https://snappfood.ir/x", "ownPage": True})
        self.assertEqual(res.json()["code"], "link_blocked")
        with mock.patch("menu.services.menu_import.sources.fetch_page",
                        return_value=("https://cafe.example/menu", "Burger 250,000 Pizza 300,000 and more text")):
            detail = self.detail(self.start({"source": "link", "url": "cafe.example/menu", "ownPage": True}))
        self.assertEqual(detail["status"], "ready")
        self.assertEqual(detail["sourceUrl"], "https://cafe.example/menu")
        self.assertIn("Burger 250,000", detail["sourceText"])

    def test_a_link_that_cannot_be_read_fails_the_scan(self):
        with mock.patch("menu.services.menu_import.sources.fetch_page",
                        side_effect=sources.SourceError("link_login", "needs a login")):
            detail = self.detail(self.start({"source": "link", "url": "cafe.example", "ownPage": True}))
        self.assertEqual(detail["status"], "failed")
        self.assertEqual(detail["errorCode"], "link_login")

    def test_excel_file_is_read_as_rows(self):
        file_id = self.file(make_xlsx(), mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            name="menu.xlsx")
        detail = self.detail(self.start({"source": "excel", "file": file_id}))
        self.assertEqual(detail["status"], "ready", detail)
        self.assertIn("Burger | 250000", TextEngine.calls[-1]["text"])
        self.assertIn("spreadsheet", TextEngine.calls[-1]["instructions"])
        res = self.start({"source": "excel", "file": file_id})
        self.assertEqual(res.status_code, 400)  # one file, one scan

    def test_a_file_must_be_what_it_says(self):
        file_id = self.file(b"not a pdf at all", mime="application/pdf", name="menu.pdf")
        res = self.start({"source": "pdf", "file": file_id})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["code"], "bad_file")

    # PDF

    def test_pdf_pages_are_billed_and_read_like_photos(self):
        file_id = self.file(make_pdf(2), mime="application/pdf", name="menu.pdf")
        res = self.start({"source": "pdf", "file": file_id})
        detail = self.detail(res)
        self.assertEqual(detail["status"], "ready", detail)
        self.assertEqual(detail["pagesCount"], 2)
        self.assertEqual(detail["freePages"], 2)
        self.assertEqual(TextEngine.calls[-1]["images"], 2)
        self.assertEqual(len(detail["pages"]), 2)  # rendered pages kept as the scan's pages
        row = MenuImport.objects.get(pk=res.json()["id"])
        self.assertEqual(UploadAsset.objects.filter(id__in=row.pages, purpose="menu_scan", status="attached").count(), 2)

    def test_too_many_pdf_pages_are_refused(self):
        billing.save_settings({"max_pages": 1}, actor=None)
        file_id = self.file(make_pdf(2), mime="application/pdf", name="menu.pdf")
        res = self.start({"source": "pdf", "file": file_id})
        self.assertEqual(res.json()["code"], "too_many_pages")

    # voice

    def test_voice_is_heard_then_read_and_billed_by_the_minute(self):
        self.transcriber()
        file_id = self.file(b"\x1aE\xdf\xa3" + b"0" * 100, mime="audio/webm", name="voice.webm")
        res = self.start({"source": "voice", "file": file_id, "seconds": 70})
        detail = self.detail(res)
        self.assertEqual(detail["status"], "ready", detail)
        # Declared 70 s (2 minutes); the provider heard 50 s: billed 1 minute.
        self.assertEqual(detail["pagesCount"], 1)
        self.assertEqual(detail["freePages"], 1)
        self.assertEqual(detail["audioSeconds"], 50)
        self.assertIn("two hundred fifty", detail["sourceText"])
        self.assertTrue(any(c.get("transcribe") == "voice.webm" for c in TextEngine.calls))
        self.assertIn("transcript", TextEngine.calls[-1]["instructions"])

    def test_voice_needs_a_speech_provider_and_a_sane_length(self):
        file_id = self.file(b"OggS" + b"0" * 100, mime="audio/ogg", name="voice.ogg")
        res = self.start({"source": "voice", "file": file_id, "seconds": 30})
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.json()["code"], "no_voice_provider")
        self.transcriber()
        res = self.start({"source": "voice", "file": file_id, "seconds": 3600})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.start({"source": "voice", "file": file_id}).status_code, 400)

    def test_prepaid_voice_longer_than_declared_is_refunded(self):
        from wallet import services as wallet

        self.transcriber()
        billing.save_settings({"daily_failures": 0, "price_per_minute": {"IRT": "1000"}}, actor=None)
        wallet.credit_business_topup(tenant=self.branch.tenant, user=self.owner, currency="IRT", amount=10_000,
                                     reference="topup-1")
        TextEngine.heard = Transcript(text="Burger two hundred fifty thousand, Pizza three hundred.", seconds=150)
        file_id = self.file(b"OggS" + b"0" * 100, mime="audio/ogg", name="voice.ogg")
        res = self.start({"source": "voice", "file": file_id, "seconds": 50})
        detail = self.detail(res)
        self.assertEqual(detail["status"], "failed")
        self.assertEqual(detail["errorCode"], "audio_longer")
        self.assertTrue(detail["refunded"])

    # sources switched off

    def test_superuser_can_switch_sources_off(self):
        billing.save_settings({"sources": {"text": False}}, actor=None)
        res = self.start({"source": "text", "text": "Burger 250,000\nPizza 300,000"})
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res.json()["code"], "source_off")
        status = self.client.get(f"{self.base()}status/").json()
        self.assertNotIn("text", status["sources"])
        self.assertIn("photos", status["sources"])
        saved = billing.save_settings({"price_per_minute": {"irt": "500"}, "blocked_domains": "A.com, b.com",
                                       "max_minutes": 5, "pictures": False}, actor=None)
        self.assertEqual(saved["price_per_minute"], {"IRT": "500"})
        self.assertEqual(saved["blocked_domains"], ["a.com", "b.com"])
        quote = self.client.get(f"{self.base()}quote/?pages=3&source=voice").json()
        self.assertEqual(quote["source"], "voice")

    # pictures

    def photo(self) -> str:
        asset_id = uuid.uuid4()
        key = f"tenants/{self.branch.tenant_id}/{asset_id}.png"
        STORE[key] = png()
        UploadAsset.objects.create(
            id=asset_id, tenant_id=self.branch.tenant_id, created_by=self.owner, purpose="menu_scan",
            mime_type="image/png", byte_size=10, storage_key=key, status="ready", entity_type="branch",
            entity_id=str(self.branch.id), expires_at=timezone.now() + timedelta(hours=1),
        )
        return str(asset_id)

    def test_dish_pictures_are_cut_offered_and_added_only_when_accepted(self):
        detail = self.detail(self.start({"pages": [self.photo()]}))
        self.assertIn("picture_box", str(TextEngine.calls[-1]["schema"]))
        items = {i["name"]: i for i in detail["draft"]["items"]}
        picture = items["Burger"]["picture"]
        self.assertEqual(picture["source"], "photo")
        self.assertFalse(picture["accept"])
        self.assertIn(picture["asset"], detail["pictures"])
        self.assertNotIn("picture_box", items["Burger"])
        crop = UploadAsset.objects.get(pk=picture["asset"])
        self.assertEqual(crop.purpose, "menu_scan")
        self.assertEqual(Image.open(io.BytesIO(STORE[crop.storage_key])).size, (240, 320))

        # The person can accept it, but cannot swap in another asset.
        def choose(detail, asset):
            draft = detail["draft"]
            for item in draft["items"]:
                if item["name"] == "Burger":
                    item["picture"] = {"source": "photo", "asset": asset, "accept": True}
            return self.client.patch(f"{self.base()}{detail['id']}/",
                                     {"draft": draft, "version": detail["draftVersion"]}, format="json").json()

        res = choose(detail, self.photo())
        burger = next(i for i in res["draft"]["items"] if i["name"] == "Burger")
        self.assertEqual(burger["picture"], {"source": "photo", "asset": picture["asset"], "accept": False})
        res = choose(res, picture["asset"])
        burger = next(i for i in res["draft"]["items"] if i["name"] == "Burger")
        self.assertEqual(burger["picture"], {"source": "photo", "asset": picture["asset"], "accept": True})
        self.assertEqual(res["summary"]["pictures"], 1)

        applied = self.client.post(f"{self.base()}{detail['id']}/apply/", {"version": res["draftVersion"]},
                                   format="json").json()
        self.assertEqual(applied["status"], "applied", applied)
        self.assertEqual(applied["applyResult"]["pictures"], 1)
        self.burger.refresh_from_db()
        self.assertIsNotNone(self.burger.image_asset_id)
        given = UploadAsset.objects.get(pk=self.burger.image_asset_id)
        self.assertEqual(given.purpose, "menu_item")
        self.assertNotEqual(given.pk, crop.pk)
        pizza = MenuItem.objects.get(branch=self.branch, name="Pizza")
        self.assertIsNone(pizza.image_asset_id)

    def test_library_pictures_are_suggested_by_name(self):
        TextEngine.result = {**RESULT, "categories": [{**RESULT["categories"][0], "items": [
            {**RESULT["categories"][0]["items"][1]}]}]}
        image = UploadAsset.objects.create(
            tenant_id=None, created_by=self.owner, purpose="catalog_image", mime_type="image/png", byte_size=10,
            storage_key=f"users/{self.owner.pk}/assets/{uuid.uuid4()}/original", status="ready", entity_type="catalog",
            expires_at=timezone.now() + timedelta(days=1),
        )
        category = CatalogCategory.objects.create(name="غذا")
        entry = CatalogItem.objects.create(name="پیتزا", translations={"en": {"name": "Pizza"}}, category=category,
                                           image_asset=image)
        detail = self.detail(self.start({"source": "text", "text": "Pizza 300,000 and more"}))
        pizza = detail["draft"]["items"][0]
        offered = {"source": "library", "asset": str(image.id), "name": entry.name, "reason": "name"}
        self.assertEqual(pizza["picture"], {**offered, "accept": False})
        self.assertEqual(pizza["picture_options"], [offered])
        billing.save_settings({"pictures": False}, actor=None)
        res = self.client.patch(f"{self.base()}{detail['id']}/", {"draft": detail["draft"], "version": 1},
                                format="json").json()
        self.assertIsNone(res["draft"]["items"][0]["picture"])

    def test_the_person_picks_one_of_several_pictures(self):
        TextEngine.result = {**RESULT, "categories": [{**RESULT["categories"][0], "items": [
            {**RESULT["categories"][0]["items"][1]}]}]}

        def picture(name, **fields):
            image = UploadAsset.objects.create(
                tenant_id=None, created_by=self.owner, purpose="catalog_image", mime_type="image/png", byte_size=10,
                storage_key=f"users/{self.owner.pk}/assets/{uuid.uuid4()}/original", status="ready",
                entity_type="catalog", expires_at=timezone.now() + timedelta(days=1),
            )
            MenuPicture.objects.create(name=name, image_asset=image, **fields)
            return str(image.id)

        exact = picture("پیتزا", keywords=["Pizza"])
        special = picture("Pizza special")
        unrelated = picture("Tea")
        detail = self.detail(self.start({"source": "text", "text": "Pizza 300,000 and more"}))
        item = detail["draft"]["items"][0]
        self.assertEqual([o["asset"] for o in item["picture_options"]], [exact, special])
        self.assertEqual(set(detail["pictures"]), {exact, special})

        def send(detail, **changes):
            draft = detail["draft"]
            draft["items"][0].update(changes)
            return self.client.patch(f"{self.base()}{detail['id']}/",
                                     {"draft": draft, "version": detail["draftVersion"]}, format="json").json()

        res = send(detail, picture={"asset": special, "accept": True})
        self.assertEqual((res["draft"]["items"][0]["picture"]["asset"], res["summary"]["pictures"]), (special, 1))
        # A rename keeps what was accepted.
        res = send(res, name="Something else")
        self.assertEqual(res["draft"]["items"][0]["picture"]["asset"], special)
        self.assertTrue(res["draft"]["items"][0]["picture"]["accept"])
        # A picture that was not offered is never taken.
        res = send(res, picture={"asset": unrelated, "accept": True})
        self.assertFalse((res["draft"]["items"][0]["picture"] or {}).get("accept"))
