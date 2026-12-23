from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.constants.rbac_seed import ROLE_PERMISSIONS
from access.models import Permission, PermissionOverride
from access.tests.helpers import make_branch, make_user
from bizcore.models import BusinessModule
from inventory.models import StockSite, StockSiteAccess
from inventory.services.access import may, visible_sites
from inventory.tests.helpers import World


class AccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.w = World()
        self.url = f"/api/inventory/tenants/{self.w.tenant.pk}/"
        self.w.receive(5, 987654)

    def get(self, user, path="", base=None):
        client = APIClient()
        if user:
            client.force_authenticate(user)
        return client.get((base or self.url) + path)

    def moves(self, user, site=None):
        return self.get(user, f"sites/{(site or self.w.site).pk}/moves/")

    def test_prices_only_with_their_own_permission(self):
        keeper, _ = self.w.staff("storekeeper")
        manager, _ = self.w.staff("manager")
        seen = self.moves(keeper)
        self.assertEqual(seen.status_code, 200, seen.content)
        self.assertEqual(seen.json()["results"][0]["qty"], "5.000000")
        self.assertNotIn(b"987654", seen.content)
        self.assertNotIn("value", seen.json()["results"][0])
        self.assertNotIn("cost_state", seen.json()["results"][0])
        for user in (manager, self.w.owner):
            self.assertEqual(self.moves(user).json()["results"][0]["value"], "987654.0000")

    def test_the_two_permissions_are_independent(self):
        self.assertNotIn("inventory.view_cost", ROLE_PERMISSIONS["storekeeper"])
        self.assertIn("inventory.transfer", ROLE_PERMISSIONS["storekeeper"])
        for role in ("cashier", "waiter", "kitchen", "marketing", "support"):
            self.assertFalse({p for p in ROLE_PERMISSIONS[role] if p.startswith(("inventory.", "approvals."))})

    def test_who_gets_in(self):
        other = World()
        branch = make_branch(self.w.tenant)
        elsewhere, _ = self.w.staff("inventory_manager", branch=branch)
        cashier, _ = self.w.staff("cashier")
        self.assertEqual(self.moves(None).status_code, 401)
        for user in (elsewhere, cashier, other.owner, make_user()):
            self.assertEqual(self.moves(user).status_code, 403)
        self.assertEqual(self.moves(self.w.owner, site=other.site).status_code, 404)
        self.assertEqual(self.get(elsewhere, "sites/").json()["results"], [])

    def test_module_off_or_paused(self):
        BusinessModule.objects.update(status="paused")
        self.assertEqual(self.moves(self.w.owner).status_code, 200)
        BusinessModule.objects.update(status="off")
        for path in ("sites/", f"sites/{self.w.site.pk}/moves/"):
            res = self.get(self.w.owner, path)
            self.assertEqual((res.status_code, res.json()["error"]["code"]), (403, "module_off"))

    def test_all_branches_does_not_open_the_central_store(self):
        site, _ = self.w.central()
        user, assignment = self.w.staff("inventory_manager", all_locations=True)
        self.assertEqual([s.pk for s in visible_sites(user, self.w.tenant.pk)], [self.w.site.pk])
        self.assertEqual(self.moves(user, site).status_code, 403)
        StockSiteAccess.objects.create(site=site, assignment=assignment, granted_by=self.w.owner)
        self.assertEqual(self.moves(user, site).status_code, 200)

    def test_an_extra_permission_opens_no_other_branch(self):
        branch = make_branch(self.w.tenant)
        far = StockSite.objects.create(tenant=self.w.tenant, kind="branch", branch=branch, pool=self.w.pool, name="Far")
        user, assignment = self.w.staff("waiter")
        PermissionOverride.objects.create(membership=assignment.membership, effect="allow", created_by=self.w.owner,
                                          permission=Permission.objects.get(slug="inventory.view"))
        self.assertEqual((self.moves(user).status_code, self.moves(user, far).status_code), (200, 403))

    def test_a_denied_permission_wins(self):
        user, assignment = self.w.staff("manager")
        PermissionOverride.objects.create(membership=assignment.membership, effect="deny", created_by=self.w.owner,
                                          permission=Permission.objects.get(slug="inventory.view_cost"))
        self.assertNotIn(b"987654", self.moves(user).content)

    def test_ended_or_read_only_assignments(self):
        user, assignment = self.w.staff("storekeeper")
        site, tenant = self.w.site.pk, self.w.tenant.pk
        assignment.mode = "read"
        assignment.save()
        self.assertTrue(may(user, tenant, site, "inventory.view"))
        self.assertFalse(may(user, tenant, site, "inventory.receive"))
        assignment.mode, assignment.valid_until = "manage", timezone.now() - timedelta(minutes=1)
        assignment.save()
        self.assertFalse(may(user, tenant, site, "inventory.view"))

    def test_a_closed_business(self):
        keeper, _ = self.w.staff("storekeeper")
        self.w.tenant.is_active = False
        self.w.tenant.save()
        for user in (keeper, self.w.owner):
            self.assertEqual(self.moves(user).status_code, 403)

    def test_new_roles_are_not_offered_yet(self):
        from access.services.rbac_bll import rbac_bll

        offered = {r["slug"] for r in rbac_bll.get_roles_with_permissions(viewer=self.w.owner)}
        self.assertFalse(offered & {"storekeeper", "inventory_manager"})
        self.assertIn("manager", offered)
