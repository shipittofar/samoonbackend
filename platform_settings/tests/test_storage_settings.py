"""Upload and storage settings: superusers edit them, uploads obey them,
and the storage keys never leave the server .env."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from access.tests.helpers import make_user
from platform_settings.models import PlatformSetting, PlatformSettingChange
from platform_settings.services import storage_secrets, storage_settings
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
    storage_secrets.forget_local()


@override_settings(**ENV)
class StorageSettingsTests(TestCase):
    def setUp(self):
        _clear()
        self.client = APIClient()
        self.root = make_user(is_superuser=True, is_staff=True)
        cors = mock.patch.object(storage_settings, "cors_status", return_value={"state": "unknown"})
        cors.start()
        self.addCleanup(cors.stop)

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
        keys = res.json()["keys"]
        self.assertEqual((keys["accessKeySet"], keys["secretKeySet"], keys["source"]), (True, True, "env"))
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
        body = res.json()
        self.assertEqual({k: body[k] for k in ("ok", "code", "message")}, {"ok": True, "code": "ok", "message": ""})
        self.assertIn("cors", body)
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


KEYS_URL = "/api/platform/storage/keys/"
NEW_ACCESS = "PANELACCESSKEY1234"
NEW_SECRET = "panel-secret-value-5678"


@override_settings(**ENV)
class StorageKeysTests(TestCase):
    """Keys entered in the console: encrypted, write-only, used everywhere."""

    def setUp(self):
        _clear()
        self.client = APIClient()
        self.root = make_user(is_superuser=True, is_staff=True)
        self.client.force_authenticate(self.root)
        cors = mock.patch.object(storage_settings, "ensure_cors", return_value={"ok": True, "code": "already"})
        cors.start()
        self.addCleanup(cors.stop)

    def tearDown(self):
        _clear()

    def put_keys(self, body, ok=True):
        with self.captureOnCommitCallbacks(execute=True):
            with mock.patch.object(
                storage_settings, "check_connection",
                return_value={"ok": ok, "code": "ok" if ok else "InvalidAccessKeyId", "message": "" if ok else "bad key"},
            ) as check:
                res = self.client.put(KEYS_URL, body, format="json")
        _clear()
        return res, check

    def test_saved_keys_are_encrypted_never_returned_and_used(self):
        res, check = self.put_keys({"accessKey": NEW_ACCESS, "secretKey": NEW_SECRET})
        self.assertEqual(res.status_code, 200, res.content)
        # Tested with the new keys against the bucket in use.
        self.assertEqual(check.call_args.kwargs["keys"], (NEW_ACCESS, NEW_SECRET))
        body = res.content.decode()
        self.assertNotIn(NEW_ACCESS, body)
        self.assertNotIn(NEW_SECRET, body)
        keys = res.json()["keys"]
        self.assertEqual(keys["source"], "panel")
        self.assertEqual(keys["accessKeyHint"], "1234")

        stored = PlatformSetting.objects.get(key=storage_secrets.SECRETS_KEY).value
        self.assertNotIn(NEW_ACCESS, str(stored))
        self.assertNotIn(NEW_SECRET, str(stored))
        change = PlatformSettingChange.objects.get(key=storage_secrets.SECRETS_KEY)
        self.assertNotIn(NEW_SECRET, str(change.new_value))

        self.assertEqual(storage_secrets.credentials(), (NEW_ACCESS, NEW_SECRET))
        # The admin view never carries them either.
        self.assertNotIn(NEW_SECRET, self.client.get(URL).content.decode())

        from uploads.object_store import _s3_client
        with mock.patch("boto3.client") as client:
            _s3_client()
        self.assertEqual(client.call_args.kwargs["aws_access_key_id"], NEW_ACCESS)
        self.assertEqual(client.call_args.kwargs["aws_secret_access_key"], NEW_SECRET)

        from uploads.storage import PlatformS3Storage
        store = PlatformS3Storage()
        store._sync()
        self.assertEqual((store.access_key, store.secret_key), (NEW_ACCESS, NEW_SECRET))

    def test_keys_that_fail_the_test_are_not_saved_unless_forced(self):
        res, _ = self.put_keys({"accessKey": NEW_ACCESS, "secretKey": NEW_SECRET}, ok=False)
        self.assertEqual(res.status_code, 400)
        self.assertFalse(PlatformSetting.objects.filter(key=storage_secrets.SECRETS_KEY).exists())
        res, check = self.put_keys({"accessKey": NEW_ACCESS, "secretKey": NEW_SECRET, "force": True}, ok=False)
        self.assertEqual(res.status_code, 200)
        check.assert_not_called()

    def test_both_keys_required_and_checked(self):
        self.assertEqual(self.put_keys({"accessKey": NEW_ACCESS})[0].status_code, 400)
        self.assertEqual(self.put_keys({"accessKey": "short", "secretKey": NEW_SECRET})[0].status_code, 400)
        self.assertEqual(self.put_keys({"accessKey": "has space here", "secretKey": NEW_SECRET})[0].status_code, 400)

    def test_removing_goes_back_to_env_keys(self):
        self.put_keys({"accessKey": NEW_ACCESS, "secretKey": NEW_SECRET})
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.delete(KEYS_URL)
        _clear()
        self.assertEqual(res.json()["keys"]["source"], "env")
        self.assertEqual(storage_secrets.credentials(), (ENV["AWS_ACCESS_KEY_ID"], ENV["AWS_SECRET_ACCESS_KEY"]))

    def test_unreadable_keys_fall_back_to_env(self):
        self.put_keys({"accessKey": NEW_ACCESS, "secretKey": NEW_SECRET})
        with override_settings(SECRET_KEY="a-different-secret-key-for-this-test"):
            _clear()
            self.assertEqual(storage_secrets.credentials()[0], ENV["AWS_ACCESS_KEY_ID"])
            status = storage_secrets.status()
            self.assertTrue(status["panelKeysUnreadable"])
            self.assertEqual(status["source"], "env")

    def test_only_superusers(self):
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.put(KEYS_URL, {"accessKey": NEW_ACCESS, "secretKey": NEW_SECRET}, format="json").status_code, 403)
        self.assertEqual(self.client.delete(KEYS_URL).status_code, 403)



@override_settings(**ENV)
class PanelWinsOverHardcodedTests(TestCase):
    """What the console saves is what every upload path and link uses."""

    def setUp(self):
        _clear()

    def tearDown(self):
        _clear()

    def _save(self, value):
        PlatformSetting.objects.update_or_create(key=storage_settings.STORAGE_KEY, defaults={"value": value})
        _clear()

    def test_media_base_url_follows_the_console(self):
        self._save({"connection": {"publicBaseUrl": "https://stsamoon.hot.ir-central1.arvanstorage.ir"}})
        self.assertEqual(storage_settings.media_base_url(), "https://stsamoon.hot.ir-central1.arvanstorage.ir")
        body = APIClient().get(POLICIES_URL).json()
        self.assertEqual(body["mediaBaseUrl"], "https://stsamoon.hot.ir-central1.arvanstorage.ir")

    def test_media_base_url_without_public_url_uses_the_bucket_in_use(self):
        from uploads.storage import PlatformS3Storage

        self._save({"connection": {"endpointUrl": "https://hot.ir-central1.arvanstorage.ir", "bucketName": "stsamoon"}})
        # Production's default storage (local dev settings use the file system).
        with mock.patch("django.core.files.storage.default_storage", PlatformS3Storage()):
            base = storage_settings.media_base_url()
        self.assertIn("stsamoon", base)
        self.assertIn("hot.ir-central1.arvanstorage.ir", base)
        self.assertNotIn("env-bucket", base)

    def test_legacy_image_fields_follow_the_console_limits(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from core.exceptions.uploads import UploadValidationException
        from core.models.mixins import _check_upload, _legacy_policy
        from menu.models import MenuItem

        self._save({"purposes": {"menu_item": {"maxMb": 1, "types": ["image/png"], "maxDimension": 800}}})
        policy = _legacy_policy(MenuItem, "image")
        self.assertEqual(policy.max_bytes, 1024 * 1024)
        self.assertEqual(policy.max_dimension, 800)
        big = SimpleUploadedFile("a.png", b"x" * (1024 * 1024 + 1), content_type="image/png")
        with self.assertRaises(UploadValidationException):
            _check_upload(policy, big)
        jpeg = SimpleUploadedFile("a.jpg", b"x" * 10, content_type="image/jpeg")
        with self.assertRaises(UploadValidationException):
            _check_upload(policy, jpeg)
        _check_upload(policy, SimpleUploadedFile("a.png", b"x" * 10, content_type="image/png"))

    def test_legacy_webp_conversion_uses_the_console_quality(self):
        import io

        from PIL import Image

        from core.utils.image import process_image_to_webp

        self._save({"images": {"webpQuality": 55}})
        buffer = io.BytesIO()
        Image.new("RGB", (40, 40), "red").save(buffer, format="PNG")

        class Field(io.BytesIO):
            name = "pic.png"

            def open(self):
                self.seek(0)

            def save(self, name, content, save=False):
                self.saved = name

        field = Field(buffer.getvalue())
        with mock.patch.object(Image.Image, "save", autospec=True) as save:
            process_image_to_webp(field)
        self.assertEqual(save.call_args.kwargs["quality"], 55)
        self.assertEqual(field.saved, "pic.webp")


class RegionalEndpointTests(TestCase):
    def test_bucket_address_becomes_the_regional_endpoint(self):
        f = storage_settings.regional_endpoint
        self.assertEqual(f("https://stsamoon.hot.ir-central1.arvanstorage.ir"), "https://hot.ir-central1.arvanstorage.ir")
        self.assertEqual(f("https://samoon.s3.ir-thr-at1.arvanstorage.ir"), "https://s3.ir-thr-at1.arvanstorage.ir")
        self.assertEqual(f("https://hot.ir-central1.arvanstorage.ir"), "https://hot.ir-central1.arvanstorage.ir")
        self.assertEqual(f("https://s3.ir-thr-at1.arvanstorage.ir"), "https://s3.ir-thr-at1.arvanstorage.ir")
        self.assertEqual(f("https://cdn.example.com"), "https://cdn.example.com")
        self.assertEqual(f(""), "")

    @override_settings(**ENV)
    def test_connection_in_use_never_carries_the_bucket_twice(self):
        _clear()
        PlatformSetting.objects.create(
            key=storage_settings.STORAGE_KEY,
            value={"connection": {"endpointUrl": "https://stsamoon.hot.ir-central1.arvanstorage.ir", "bucketName": "stsamoon"}},
        )
        _clear()
        self.assertEqual(storage_settings.connection()["endpointUrl"], "https://hot.ir-central1.arvanstorage.ir")
        _clear()


CORS_URL = "/api/platform/storage/cors/"


class _FakeBucket:
    """A bucket client that only knows CORS."""

    def __init__(self, rules=None):
        self.rules = rules
        self.put_calls = []

    def head_bucket(self, Bucket):
        return {}

    def get_bucket_cors(self, Bucket):
        from botocore.exceptions import ClientError

        if self.rules is None:
            raise ClientError({"Error": {"Code": "NoSuchCORSConfiguration"}}, "GetBucketCors")
        return {"CORSRules": self.rules}

    def put_bucket_cors(self, Bucket, CORSConfiguration):
        self.put_calls.append(CORSConfiguration)
        self.rules = CORSConfiguration["CORSRules"]


@override_settings(
    **ENV,
    CORS_ALLOWED_ORIGINS=["https://kadover.ir"],
    PUBLIC_SITE_URL="https://www.kadover.ir/",
)
class BucketCorsTests(TestCase):
    def setUp(self):
        _clear()
        self.client = APIClient()
        self.root = make_user(is_superuser=True, is_staff=True)

    def tearDown(self):
        _clear()

    def _with(self, bucket):
        return mock.patch.object(storage_settings, "_bucket_client", return_value=bucket)

    def test_site_origins_come_from_the_server_settings(self):
        origins = storage_settings.site_origins()
        self.assertIn("https://kadover.ir", origins)
        self.assertIn("https://www.kadover.ir", origins)

    def test_status_missing_incomplete_ok(self):
        with self._with(_FakeBucket(None)):
            self.assertEqual(storage_settings.cors_status()["state"], "missing")
        partial = [{"AllowedOrigins": ["https://kadover.ir"], "AllowedMethods": ["GET", "PUT"]}]
        with self._with(_FakeBucket(partial)):
            status = storage_settings.cors_status()
        self.assertEqual(status["state"], "incomplete")
        self.assertEqual(status["missingOrigins"], ["https://www.kadover.ir"])
        with self._with(_FakeBucket([{"AllowedOrigins": ["*"], "AllowedMethods": ["GET", "PUT"]}])):
            self.assertEqual(storage_settings.cors_status()["state"], "ok")

    def test_apply_keeps_other_rules_and_adds_the_website(self):
        other = {"AllowedOrigins": ["https://other.example"], "AllowedMethods": ["GET"]}
        bucket = _FakeBucket([other])
        with self._with(bucket):
            result = storage_settings.apply_cors(user=self.root)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["cors"]["state"], "ok")
        rules = bucket.put_calls[-1]["CORSRules"]
        self.assertIn(other, rules)
        self.assertIn("https://www.kadover.ir", rules[-1]["AllowedOrigins"])
        # Applying again replaces our rule instead of piling up copies.
        with self._with(bucket):
            storage_settings.apply_cors(user=self.root)
        self.assertEqual(len(bucket.rules), 2)
        self.assertTrue(PlatformSettingChange.objects.filter(key=storage_settings.CORS_LOG_KEY).exists())

    def test_endpoint_is_superusers_only(self):
        self.client.force_authenticate(make_user())
        self.assertEqual(self.client.get(CORS_URL).status_code, 403)
        self.assertEqual(self.client.post(CORS_URL).status_code, 403)

    def test_endpoint_reports_and_sets(self):
        bucket = _FakeBucket(None)
        self.client.force_authenticate(self.root)
        with self._with(bucket):
            self.assertEqual(self.client.get(CORS_URL).json()["state"], "missing")
            body = self.client.post(CORS_URL).json()
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["cors"]["state"], "ok")

    def test_saving_a_new_bucket_sets_cors(self):
        bucket = _FakeBucket(None)
        self.client.force_authenticate(self.root)
        with self._with(bucket), self.captureOnCommitCallbacks(execute=True):
            res = self.client.put(
                URL,
                {"settings": {"connection": {"bucketName": "stsamoon",
                                             "endpointUrl": "https://hot.ir-central1.arvanstorage.ir"}},
                 "force": True},
                format="json",
            )
        self.assertEqual(res.status_code, 200, res.content)
        self.assertTrue(res.json()["corsSetup"]["ok"], res.json()["corsSetup"])
        self.assertEqual(len(bucket.put_calls), 1)

    def test_connection_test_reports_cors(self):
        with self._with(_FakeBucket(None)):
            result = storage_settings.check_connection(storage_settings.connection())
        self.assertTrue(result["ok"])
        self.assertEqual(result["cors"]["state"], "missing")
