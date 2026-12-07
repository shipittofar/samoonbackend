"""GET /api/public/discover/ — the branch's own reservation switch.

Branch.reservations_enabled is the only rule for "takes reservations": not
the tenant's featureFlags, business type, or table count.
"""
from django.core.cache import cache
from django.test import TestCase
from django.test.utils import override_settings
from rest_framework.test import APIClient

from core.cache import CacheKeys
from tenants.selectors import TenantDataAccessLayer
from tenants.tests.test_public_discover import DISCOVER_URL, make_branch, make_tenant

LOCMEM = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "discover-reservations-tests",
    }
}


class DiscoverReservationsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def _by_slug(self, response):
        return {row["slug"]: row for row in response.data["results"]}

    def test_branch_exposes_its_own_reservation_switch(self):
        tenant = make_tenant(name="Mixed")
        make_branch(tenant, name="Books", reservations_enabled=True)
        make_branch(tenant, name="No Books", reservations_enabled=False)

        response = self.client.get(DISCOVER_URL)

        branches = {b["name"]: b for b in response.data["results"][0]["branches"]}
        self.assertIs(branches["Books"]["reservationsEnabled"], True)
        self.assertIs(branches["No Books"]["reservationsEnabled"], False)

    def test_filter_keeps_only_businesses_and_branches_that_take_reservations(self):
        mixed = make_tenant(name="Mixed")
        make_branch(mixed, name="Books", reservations_enabled=True)
        make_branch(mixed, name="No Books", reservations_enabled=False)
        none = make_tenant(name="None")
        make_branch(none, name="Off", reservations_enabled=False)

        response = self.client.get(DISCOVER_URL, {"reservations": "true"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)
        row = self._by_slug(response)[mixed.slug]
        self.assertEqual([b["name"] for b in row["branches"]], ["Books"])
        self.assertNotIn(none.slug, self._by_slug(response))

    def test_tenant_feature_flag_does_not_decide(self):
        flag_on = make_tenant(
            name="Flag On",
            settings={"featureFlags": {"reservations.enabled": True}},
        )
        make_branch(flag_on, reservations_enabled=False)
        flag_off = make_tenant(
            name="Flag Off",
            settings={"featureFlags": {"reservations.enabled": False}},
        )
        make_branch(flag_off, reservations_enabled=True)

        slugs = set(self._by_slug(self.client.get(DISCOVER_URL, {"reservations": "1"})))

        self.assertEqual(slugs, {flag_off.slug})

    def test_business_type_does_not_decide(self):
        restaurant = make_tenant(name="Restaurant", business_types=["restaurant"])
        make_branch(restaurant, reservations_enabled=False)
        shop = make_tenant(name="Shop", business_types=["cafe"])
        make_branch(shop, reservations_enabled=True)

        slugs = set(self._by_slug(self.client.get(DISCOVER_URL, {"reservations": "true"})))

        self.assertEqual(slugs, {shop.slug})

    def test_without_filter_every_business_is_listed(self):
        make_branch(make_tenant(name="A"), reservations_enabled=True)
        make_branch(make_tenant(name="B"), reservations_enabled=False)

        for value in (None, "false", "0", ""):
            params = {} if value is None else {"reservations": value}
            self.assertEqual(self.client.get(DISCOVER_URL, params).data["count"], 2)

    @override_settings(CACHES=LOCMEM)
    def test_filter_does_not_trim_the_cached_list(self):
        cache.clear()
        tenant = make_tenant(name="Mixed")
        make_branch(tenant, name="Books", reservations_enabled=True)
        make_branch(tenant, name="No Books", reservations_enabled=False)

        self.client.get(DISCOVER_URL, {"reservations": "true"})
        response = self.client.get(DISCOVER_URL)

        self.assertEqual(len(response.data["results"][0]["branches"]), 2)

    @override_settings(CACHES=LOCMEM)
    def test_switch_change_reaches_discover_after_invalidation(self):
        cache.clear()
        tenant = make_tenant(name="Toggle")
        branch = make_branch(tenant, reservations_enabled=False)
        self.assertEqual(self.client.get(DISCOVER_URL, {"reservations": "true"}).data["count"], 0)

        branch.reservations_enabled = True
        branch.save()
        TenantDataAccessLayer._refresh_discover_list_cache()

        self.assertEqual(self.client.get(DISCOVER_URL, {"reservations": "true"}).data["count"], 1)

    @override_settings(CACHES=LOCMEM)
    def test_cache_written_before_the_field_existed_is_rebuilt(self):
        cache.clear()
        tenant = make_tenant(name="Old Cache")
        make_branch(tenant, reservations_enabled=True)
        TenantDataAccessLayer._refresh_discover_list_cache()
        rows = cache.get(CacheKeys.DISCOVER_LIST)
        for row in rows:
            for branch in row["branches"]:
                branch.pop("reservations_enabled")
        cache.set(CacheKeys.DISCOVER_LIST, rows)

        response = self.client.get(DISCOVER_URL, {"reservations": "true"})

        self.assertEqual(response.data["count"], 1)
        self.assertIs(response.data["results"][0]["branches"][0]["reservationsEnabled"], True)
