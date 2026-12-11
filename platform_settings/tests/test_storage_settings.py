"""Upload and storage settings: superusers edit them, uploads obey them,
and the storage keys never leave the server .env."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from access.tests.helpers import make_user
from platform_settings.models import PlatformSetting, PlatformSettingChange
from platform_settings.services import storage_settings
from uploads.purposes import get_purpose

URL = "/api/platform/storage/"
TEST_URL = "/api/platform/storage/test/"
POLICIES_URL = "/api/platform/upload-policies/"

ENV = dict(
    AWS_S3_ENDPOINT_URL="https://env.example.ir",
    AWS_STORAGE_BUCKET_NAME="env-bucket",
    AWS_S3_REGION_NAME="default",
    AWS_ACCESS_KEY_ID="AKIA-SHOULD-NEVER-SHOW",
    AWS_SECRET_ACCESS_KEY="SECRET-SHOULD-NEVER-SHOW",
    UPLOADS_PUBLIC_BASE_URL="",
)


def _clear():
    cache.clear()
    storage_settings._forget_local()


@override_settings(**ENV)
class StorageSettingsTests(TestCase):
    def setUp(self):
        _clear()
        self.client = APIClient()
        self.root = make_user(is_superuser=True, is_staff=True)

    def tearDown(self):
        _clear()

    def put(self, body, user=None):
        self.client.force_authenticate(user or self.root)
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.put(URL, body, format="json")
        storage_settings._forget_local()
        return res

    def test_only_superusers_read_or_write(self):
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(URL).status_code, (401, 403))
        owner = make_user()
        self.client.force_authenticate(owner)
        self.assertEqual(self.client.get(URL).status_code, 403)
        self.assertEqual(self.put({"settings": {"images": {"webpQuality": 70}}}, user=owner).status_code, 403)
        self.assertEqual(self.client.post(TEST_URL, {}, format="json").status_code, 403)

    def test_keys_are_reported_as_set_but_never_shown(self):
        self.client.force_authenticate(self.root)
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["keys"], {"accessKeySet": True, "secretKeySet": True})
        self.assertNotIn("SHOULD-NEVER-SHOW", res.content.decode())
        self.assertEqual(res.json()["connection"]["bucketName"], "env-bucket")

    def test_keys_are_never_accepted(self):
        res = self.put({"settings": {"connection": {"bucketName": "env-bucket", "secretKey": "x"}}})
        self.assertEqual(res.status_code, 400)
        self.assertFalse(PlatformSetting.objects.filter(key=storage_settings.STORAGE_KEY).exists())

    def test_limits_apply_to_uploads_and_public_policies(self):
        res = self.put({
            "settings": {
                "purposes": {
                    "menu_item": {"maxMb": 3, "types": ["image/jpeg", "image/png"], "maxDimension": 1200},
                    "menu_source": {"maxMb": 40},
                },
                "images": {"webpQuality": 70},
                "reviews": {"maxPhotos": 2},
            },
            "reason": "smaller menu pictures",
        })
        self.assertEqual(res.status_code, 200, res.content)
        policy = get_purpose("menu_item")
        self.assertEqual(policy.max_bytes, 3 * 1024 * 1024)
        self.assertEqual(policy.allowed_mime_types, frozenset({"image/jpeg", "image/png"}))
        self.assertEqual(policy.allowed_extensions, frozenset({"jpg", "jpeg", "png"}))
        self.assertEqual(policy.max_dimension, 1200)
        self.assertEqual(get_purpose("menu_source").max_bytes, 40 * 1024 * 1024)
        # Untouched purposes keep the built-in rules.
        self.assertEqual(get_purpose("tenant_logo").max_bytes, 10 * 1024 * 1024)
        self.assertEqual(storage_settings.webp_quality(), 70)
        self.assertEqual(storage_settings.review_max_photos(), 2)

        self.client.force_authenticate(None)
        body = self.client.get(POLICIES_URL, HTTP_AUTHORIZATION="Bearer expired").json()
        self.assertEqual(body["purposes"]["menu_item"]["maxBytes"], 3 * 1024 * 1024)
        self.assertEqual(body["reviewMaxPhotos"], 2)

        change = PlatformSettingChange.objects.get(key=storage_settings.STORAGE_KEY)
        self.assertEqual(change.reason, "smaller menu pictures")

    def test_types_only_narrow_and_only_for_pictures(self):
        self.assertEqual(self.put({"settings": {"purposes": {"menu_item": {"types": ["application/pdf"]}}}}).status_code, 400)
        self.assertEqual(self.put({"settings": {"purposes": {"menu_source": {"types": ["application/pdf"]}}}}).status_code, 400)
        self.assertEqual(self.put({"settings": {"purposes": {"nope": {"maxMb": 2}}}}).status_code, 400)
        self.assertEqual(self.put({"settings": {"purposes": {"menu_item": {"maxMb": 500}}}}).status_code, 400)
        self.assertEqual(self.put({"settings": {"images": {"webpQuality": 10}}}).status_code, 400)

    def test_new_bucket_must_pass_the_connection_test(self):
        with mock.patch.object(storage_settings, "check_connection", return_value={"ok": False, "code": "404", "message": "not found"}) as check:
            res = self.put({"settings": {"connection": {"bucketName": "other-bucket"}}})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(check.call_args.args[0]["bucketName"], "other-bucket")
        self.assertEqual(storage_settings.connection()["bucketName"], "env-bucket")

        with mock.patch.object(storage_settings, "check_connection", return_value={"ok": True, "code": "ok", "message": ""}):
            res = self.put({"settings": {"connection": {"bucketName": "other-bucket", "publicBaseUrl": "https://cdn.example.ir/"}}})
        self.assertEqual(res.status_code, 200, res.content)
        conn = storage_settings.connection()
        self.assertEqual(conn["bucketName"], "other-bucket")
        self.assertEqual(conn["endpointUrl"], "https://env.example.ir")
        self.assertEqual(storage_settings.public_url("tenants/1/a b.webp"), "https://cdn.example.ir/tenants/1/a%20b.webp")

        # Forcing skips the test.
        with mock.patch.object(storage_settings, "check_connection") as check:
            res = self.put({"settings": {"connection": {"bucketName": "third-bucket"}}, "force": True})
        self.assertEqual(res.status_code, 200)
        check.assert_not_called()

    def test_public_base_url_must_be_https(self):
        res = self.put({"settings": {"connection": {"publicBaseUrl": "http://cdn.example.ir"}}})
        self.assertEqual(res.status_code, 400)

    def test_connection_test_reports_without_keys(self):
        self.client.force_authenticate(self.root)
        with mock.patch("boto3.client") as client:
            client.return_value.head_bucket.return_value = {}
            res = self.client.post(TEST_URL, {"connection": {"bucketName": "try-bucket"}}, format="json")
        self.assertEqual(res.json(), {"ok": True, "code": "ok", "message": ""})
        self.assertEqual(client.return_value.head_bucket.call_args.kwargs, {"Bucket": "try-bucket"})
        self.assertNotIn("SHOULD-NEVER-SHOW", res.content.decode())

    @override_settings(AWS_ACCESS_KEY_ID="", AWS_SECRET_ACCESS_KEY="")
    def test_connection_test_without_keys(self):
        self.client.force_authenticate(self.root)
        res = self.client.post(TEST_URL, {}, format="json")
        self.assertEqual(res.json()["code"], "keys_missing")

    def test_reset_goes_back_to_defaults(self):
        self.put({"settings": {"images": {"webpQuality": 60}}})
        self.assertEqual(storage_settings.webp_quality(), 60)
        self.client.force_authenticate(self.root)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(URL).status_code, 200)
        storage_settings._forget_local()
        self.assertEqual(storage_settings.webp_quality(), storage_settings.DEFAULT_WEBP_QUALITY)


@override_settings(**ENV)
class PlatformS3StorageTests(TestCase):
    def setUp(self):
        _clear()

    def tearDown(self):
        _clear()

    def test_follows_the_connection_and_public_base_url(self):
        from uploads.storage import PlatformS3Storage

        store = PlatformS3Storage()
        store._sync()
        self.assertEqual(store.bucket_name, "env-bucket")
        PlatformSetting.objects.create(
            key=storage_settings.STORAGE_KEY,
            value={"connection": {"bucketName": "new-bucket", "publicBaseUrl": "https://cdn.example.ir"}},
        )
        _clear()
        store._sync()
        self.assertEqual(store.bucket_name, "new-bucket")
        self.assertEqual(store.endpoint_url, "https://env.example.ir")
        self.assertEqual(store.url("tenants/1/x.webp"), "https://cdn.example.ir/tenants/1/x.webp")
