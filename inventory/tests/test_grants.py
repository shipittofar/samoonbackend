"""Branch people cannot open, or decide about, a central store."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.models import Permission
from access.tests.helpers import get_role
from inventory.models import StockSiteAccess
from inventory.services.access import may, permissions_at
from inventory.tests.helpers import World


class CentralStoreGrantTests(TestCase):
    def setUp(self):
        cache.clear()
        self.w = World()
        self.central, _ = self.w.central()
        self.manager, _ = self.w.staff("manager")
        self.keeper, self.role = self.w.staff("storekeeper")
        self.open(self.role)

    def open(self, assignment):
        StockSiteAccess.objects.create(site=self.central, assignment=assignment, granted_by=self.w.owner)

    def call(self, user, method, path, body=None):
        client = APIClient()
        client.force_authenticate(user)
        return getattr(client, method)(f"/api/authorization/tenants/{self.w.tenant.pk}/{path}", body, format="json").status_code

    def tries(self, user):
        extra = {"permission_id": str(Permission.objects.get(slug="inventory.view_cost").pk), "effect": "allow"}
        return (self.call(user, "post", f"memberships/{self.role.membership_id}/permission-overrides/", extra),
                self.call(user, "patch", f"staff-assignments/{self.role.pk}/", {"role_id": str(get_role("manager").pk)}),
                self.call(user, "delete", f"staff-assignments/{self.role.pk}/"))

    def test_a_manager_without_the_store_decides_nothing_about_its_people(self):
        everywhere, _ = self.w.staff("manager", all_locations=True)
        for user in (self.manager, everywhere):
            self.assertEqual(self.tries(user), (403, 403, 403))
        self.assertNotIn("inventory.view_cost", permissions_at(self.keeper, self.central))

    def test_one_who_was_given_the_store_does(self):
        manager, role = self.w.staff("manager")
        self.open(role)
        self.assertEqual(self.tries(manager), (201, 200, 200))

    def test_the_owner_does(self):
        self.assertEqual(self.tries(self.w.owner), (201, 200, 200))

    def test_a_new_role_never_opens_it(self):
        person, role = self.w.staff("waiter")
        self.assertEqual(self.call(self.manager, "post", "staff-assignments/", {
            "membership_id": str(role.membership_id), "role_id": str(get_role("storekeeper").pk),
            "location_ids": [str(self.w.branch.pk)], "all_locations": False}), 201)
        self.assertTrue(may(person, self.w.tenant.pk, self.w.site.pk, "inventory.view"))
        self.assertFalse(may(person, self.w.tenant.pk, self.central.pk, "inventory.view"))
