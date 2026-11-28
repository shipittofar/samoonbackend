"""Console order lists: who may read them.

The owner and platform superusers have owner-level access to every tenant,
the same rule the rest of the console uses (pending count, reservations).
"""
from django.test import TestCase
from rest_framework.test import APIClient

from orders.tests.test_console_tenant_customers import (
    make_branch,
    make_order,
    make_tenant_with_owner,
    make_user,
)
from tenants.models.tenant import OwnerStatus

BRANCH_URL = "/api/orders/console-orders/tenants/{t}/branches/{b}/"
TENANT_URL = "/api/orders/console-orders/tenants/{t}/branches/"
CUSTOMERS_URL = "/api/orders/console-orders/tenants/{t}/customers/"


class ConsoleOrdersAccessTests(TestCase):
    def setUp(self):
        self.owner_user, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant)
        make_order(self.branch, customer=make_user())
        self.urls = [
            BRANCH_URL.format(t=self.tenant.id, b=self.branch.id),
            TENANT_URL.format(t=self.tenant.id),
            CUSTOMERS_URL.format(t=self.tenant.id),
        ]

    def get_all(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return [client.get(url) for url in self.urls]

    def test_owner_reads_all_lists(self):
        for res in self.get_all(self.owner_user):
            self.assertEqual(res.status_code, 200, res.data)

    def test_platform_superuser_reads_all_lists(self):
        root = make_user(is_superuser=True, is_staff=True)
        branch_res, tenant_res, customers_res = self.get_all(root)
        for res in (branch_res, tenant_res, customers_res):
            self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(branch_res.data["count"], 1)
        self.assertEqual(tenant_res.data["count"], 1)

    def test_other_user_is_refused(self):
        for res in self.get_all(make_user()):
            self.assertEqual(res.status_code, 403, res.data)

    def test_inactive_superuser_is_refused(self):
        for res in self.get_all(make_user(is_superuser=True, is_active=False)):
            self.assertIn(res.status_code, (401, 403))

    def test_suspended_owner_is_refused(self):
        self.tenant.owner.status = OwnerStatus.SUSPENDED
        self.tenant.owner.save(update_fields=["status"])
        for res in self.get_all(self.owner_user):
            self.assertEqual(res.status_code, 403, res.data)


class ConsoleOrdersStaffAccessTests(TestCase):
    """Staff with orders.view read orders only at the branches they work at."""

    def setUp(self):
        from orders.tests.test_console_pending_order_count import (
            assign_role,
            make_branch as make_active_branch,
            make_order as make_pending_order,
            make_tenant_with_owner as make_active_tenant,
        )

        self.assign_role = assign_role
        self.owner, self.tenant = make_active_tenant()
        self.branch_a = make_active_branch(self.tenant, name="A")
        self.branch_b = make_active_branch(self.tenant, name="B")
        for _ in range(2):
            make_pending_order(self.branch_a)
        for _ in range(3):
            make_pending_order(self.branch_b)

    def client_for(self, user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def test_waiter_reads_own_branch_only(self):
        waiter = make_user()
        self.assign_role(waiter, self.tenant, "waiter", branch=self.branch_a)
        client = self.client_for(waiter)

        own = client.get(BRANCH_URL.format(t=self.tenant.id, b=self.branch_a.id))
        self.assertEqual(own.status_code, 200, own.data)
        self.assertEqual(own.data["count"], 2)
        other = client.get(BRANCH_URL.format(t=self.tenant.id, b=self.branch_b.id))
        self.assertEqual(other.status_code, 403, other.data)

    def test_waiter_all_orders_view_is_limited_to_own_branch(self):
        waiter = make_user()
        self.assign_role(waiter, self.tenant, "waiter", branch=self.branch_a)
        client = self.client_for(waiter)

        everything = client.get(TENANT_URL.format(t=self.tenant.id))
        self.assertEqual(everything.status_code, 200, everything.data)
        self.assertEqual(everything.data["count"], 2)

        filtered = client.get(TENANT_URL.format(t=self.tenant.id), {"branch_id": str(self.branch_b.id)})
        self.assertEqual(filtered.status_code, 403, filtered.data)

    def test_owner_all_orders_view_sees_every_branch(self):
        res = self.client_for(self.owner).get(TENANT_URL.format(t=self.tenant.id))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data["count"], 5)

    def test_staff_without_orders_view_is_refused(self):
        support = make_user()
        self.assign_role(support, self.tenant, "support", branch=self.branch_a)
        client = self.client_for(support)
        for url in (BRANCH_URL.format(t=self.tenant.id, b=self.branch_a.id), TENANT_URL.format(t=self.tenant.id)):
            res = client.get(url)
            self.assertEqual(res.status_code, 403, res.data)

    def test_waiter_still_cannot_read_customers(self):
        waiter = make_user()
        self.assign_role(waiter, self.tenant, "waiter", branch=self.branch_a)
        res = self.client_for(waiter).get(CUSTOMERS_URL.format(t=self.tenant.id))
        self.assertEqual(res.status_code, 403, res.data)

    def test_bad_branch_filter_is_refused_cleanly(self):
        res = self.client_for(self.owner).get(TENANT_URL.format(t=self.tenant.id), {"branch_id": "not-a-uuid"})
        self.assertEqual(res.status_code, 400, res.data)  # the app's BranchNotFoundException
        self.assertEqual(res.data["error"]["code"], "branch_not_found")
