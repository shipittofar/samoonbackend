"""AI providers: encrypted keys, country routing and the superuser API."""
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from ai import secrets
from ai.models import AIProvider
from ai.router import providers_for
from menu.tests.test_tags import make_user


class ProviderTests(TestCase):
    def test_keys_are_encrypted_and_only_hinted(self):
        provider = AIProvider(name="A", kind="anthropic", model="m", countries=["*"])
        provider.set_api_key("sk-secret-9876")
        provider.save()
        provider.refresh_from_db()
        self.assertNotIn("sk-secret", provider.api_key_encrypted)
        self.assertEqual(provider.api_key_hint, "9876")
        self.assertEqual(provider.api_key(), "sk-secret-9876")
        with override_settings(AI_KEYS_SECRET="another-secret"):
            with self.assertRaises(secrets.SecretUnreadable):
                provider.api_key()

    def test_providers_for_a_country_in_priority_order(self):
        AIProvider.objects.create(name="Global", kind="anthropic", model="m", countries=["*"], priority=50)
        AIProvider.objects.create(name="Gulf", kind="openai_compatible", model="m", countries=["AE", "SA"], priority=10,
                                  base_url="https://example.invalid/v1")
        AIProvider.objects.create(name="Off", kind="anthropic", model="m", countries=["*"], is_active=False)
        self.assertEqual([p.name for p in providers_for("AE")], ["Gulf", "Global"])
        self.assertEqual([p.name for p in providers_for("IR")], ["Global"])

    def test_superuser_api_never_returns_the_key(self):
        admin = make_user(suffix="admin")
        admin.is_superuser = True
        admin.is_staff = True
        admin.save()
        client = APIClient()
        client.force_authenticate(admin)
        res = client.post("/api/ai/admin/providers/", {
            "name": "Claude", "kind": "anthropic", "model": "claude-opus-5-5", "apiKey": "sk-ant-abcd1234",
            "countries": ["ae", "TR"],
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        body = res.json()
        self.assertNotIn("sk-ant", str(body))
        self.assertEqual((body["apiKeyHint"], body["countries"]), ("1234", ["AE", "TR"]))
        bad = client.post("/api/ai/admin/providers/", {"name": "X", "kind": "anthropic", "model": "m",
                                                       "apiKey": "k", "countries": ["ZZ"]}, format="json")
        self.assertEqual(bad.status_code, 400)
        client.force_authenticate(make_user(suffix="nobody"))
        self.assertEqual(client.get("/api/ai/admin/providers/").status_code, 403)


class GapGPTTests(TestCase):
    def _provider(self, **kw):
        provider = AIProvider(name="GapGPT", kind="gapgpt", model="gpt-4o", countries=["IR"], **kw)
        provider.set_api_key("gap-key-1234")
        provider.save()
        return provider

    def test_engine_defaults_to_gapgpt_address_and_whisper(self):
        from ai.engines import get_engine
        from ai.engines.openai_compatible import GapGPTEngine

        engine = get_engine(self._provider())
        self.assertIsInstance(engine, GapGPTEngine)
        self.assertEqual(engine.base_url(), "https://api.gapgpt.ir/v1")
        self.assertTrue(engine.can_transcribe())
        self.assertEqual(engine.options["json_mode"], "object")
        cdn = get_engine(self._provider(base_url="https://api.gapapi.com/v1/",
                                        options={"transcribe_model": "", "json_mode": "schema"}))
        self.assertEqual(cdn.base_url(), "https://api.gapapi.com/v1")
        self.assertFalse(cdn.can_transcribe())
        self.assertEqual(cdn.options["json_mode"], "schema")

    def test_extract_calls_gapgpt_with_the_key(self):
        import json
        from unittest import mock

        from ai.engines import get_engine
        from ai.engines import openai_compatible

        answer = mock.Mock(status=200, data=json.dumps({
            "model": "gpt-4o", "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            "choices": [{"finish_reason": "stop", "message": {"content": '{"items": []}'}}],
        }).encode())
        with mock.patch.object(openai_compatible._http, "request", return_value=answer) as request:
            result = get_engine(self._provider()).extract(images=[], instructions="Read.", schema={"type": "object"},
                                                          text="menu")
        method, url = request.call_args.args
        body = json.loads(request.call_args.kwargs["body"])
        self.assertEqual((method, url), ("POST", "https://api.gapgpt.ir/v1/chat/completions"))
        self.assertEqual(request.call_args.kwargs["headers"]["Authorization"], "Bearer gap-key-1234")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(result.data, {"items": []})

    def test_api_needs_no_address_and_refuses_other_hosts(self):
        admin = make_user(suffix="gapadmin")
        admin.is_superuser = True
        admin.is_staff = True
        admin.save()
        client = APIClient()
        client.force_authenticate(admin)
        res = client.post("/api/ai/admin/providers/", {
            "name": "GapGPT", "kind": "gapgpt", "model": "gpt-4o", "apiKey": "gap-abcd", "countries": ["IR"],
        }, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertTrue(res.json()["canTranscribe"])
        bad = client.post("/api/ai/admin/providers/", {
            "name": "G", "kind": "gapgpt", "model": "gpt-4o", "apiKey": "k", "baseUrl": "https://evil.example/v1",
        }, format="json")
        self.assertEqual(bad.status_code, 400)
        self.assertIn("baseUrl", bad.json())
        moved = client.patch(f"/api/ai/admin/providers/{res.json()['id']}/",
                             {"baseUrl": "https://api.gapapi.com/v1"}, format="json")
        self.assertEqual(moved.status_code, 200, moved.content)
