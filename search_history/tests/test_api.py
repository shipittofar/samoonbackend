"""/api/search-history/: a signed-in customer's places and searches, most used first."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from search_history.api import MAX_PER_LIST
from search_history.models import SearchHistoryEntry
from tenants.tests.test_branch_update import make_user

URL = "/api/search-history/"


class SearchHistoryTests(TestCase):
    def setUp(self):
        self.user = make_user()
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def use(self, label, kind="place", scope="where"):
        return self.client.post(URL, {"kind": kind, "scope": scope, "label": label}, format="json")

    def labels(self, kind="place", scope="where"):
        return [r["label"] for r in self.client.get(URL, {"kind": kind, "scope": scope}).json()["results"]]

    def test_most_used_first_then_most_recent(self):
        for label in ("تهران", "بابل", "بابل", "رشت", "بابل", "تهران"):
            self.assertEqual(self.use(label).status_code, 201)
        self.assertEqual(self.labels(), ["بابل", "تهران", "رشت"])
        counts = {r["label"]: r["count"] for r in self.client.get(URL, {"kind": "place", "scope": "where"}).json()["results"]}
        self.assertEqual(counts, {"بابل": 3, "تهران": 2, "رشت": 1})

    def test_same_search_typed_differently_is_one_entry(self):
        self.use("اسلام آباد")
        self.use("اسلام‌آباد")
        self.use(" اسلام  آباد ")
        self.assertEqual(SearchHistoryEntry.objects.get().count, 3)

    def test_lists_are_separate(self):
        self.use("پیتزا", kind="query", scope="discover")
        self.use("تهران")
        self.assertEqual(self.labels(kind="query", scope="discover"), ["پیتزا"])
        self.assertEqual(self.labels(), ["تهران"])

    def test_delete_one_and_clear_all(self):
        first = self.use("تهران").json()["id"]
        self.use("رشت")
        self.use("پیتزا", kind="query", scope="discover")
        self.assertEqual(self.client.delete(f"{URL}{first}/").status_code, 204)
        self.assertEqual(self.labels(), ["رشت"])
        self.client.delete(f"{URL}?kind=place&scope=where")
        self.assertEqual(self.labels(), [])
        self.assertEqual(self.labels(kind="query", scope="discover"), ["پیتزا"])

    def test_only_own_history(self):
        other = make_user()
        theirs = SearchHistoryEntry.objects.create(
            user=other, kind="place", scope="where", key="x", label="x", last_used_at=timezone.now(),
        )
        self.assertEqual(self.labels(), [])
        self.client.delete(f"{URL}{theirs.id}/")
        self.assertTrue(SearchHistoryEntry.objects.filter(pk=theirs.pk).exists())

    def test_guest_cookie_history_merges_on_sign_in(self):
        self.use("تهران")
        old = (timezone.now() - timedelta(days=3)).isoformat()
        body = {"items": [
            {"kind": "place", "scope": "where", "label": "بابل", "count": 4, "lastUsedAt": old},
            {"kind": "place", "scope": "where", "label": "تهران", "count": 1, "lastUsedAt": old},
            {"kind": "bogus", "scope": "where", "label": "x"},
            {"kind": "query", "scope": "discover", "label": ""},
        ]}
        self.assertEqual(self.client.post(f"{URL}merge/", body, format="json").json()["merged"], 2)
        self.assertEqual(self.labels(), ["بابل", "تهران"])
        self.assertEqual(SearchHistoryEntry.objects.get(label="تهران").count, 2)

    def test_list_is_bounded(self):
        for i in range(MAX_PER_LIST + 5):
            self.use(f"city {i}")
        self.assertEqual(SearchHistoryEntry.objects.filter(user=self.user).count(), MAX_PER_LIST)

    def test_bad_input_and_guests_refused(self):
        self.assertEqual(self.client.post(URL, {"kind": "place", "scope": "nowhere", "label": "x"}, format="json").status_code, 400)
        self.assertEqual(self.use("   ").status_code, 400)
        self.assertEqual(APIClient().get(URL, {"kind": "place", "scope": "where"}).status_code, 401)
