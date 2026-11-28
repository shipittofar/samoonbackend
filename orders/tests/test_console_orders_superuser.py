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
