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
