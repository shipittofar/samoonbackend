"""Invite flow: find one user by full email or phone, then invite with a first role."""
import uuid

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from access.models import AssignmentStatus, Role, StaffAssignment, StaffMembership, StaffMembershipStatus
from tenants.models import Branch

from access.tests.test_staff_assignment_api import make_tenant, make_user


class StaffUserLookupTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner_user, self.tenant = make_tenant()
        self.person = make_user(
            phone_number="+989121234567",
            email="Reza.Ahmadi@Example.com",
            first_name="Reza",
            last_name="Ahmadi",
        )
        self.url = f"/api/authorization/tenants/{self.tenant.id}/staff-memberships/lookup-user/"
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner_user)

    def lookup(self, identifier):
        return self.client.post(self.url, {"identifier": identifier}, format="json")

    def test_finds_by_email_case_insensitive(self):
        res = self.lookup("reza.ahmadi@example.com")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.data["found"])
        self.assertEqual(res.data["user"]["id"], str(self.person.id))
        self.assertEqual(res.data["user"]["first_name"], "Reza")
        self.assertEqual(res.data["user"]["contact"], "Re***@Example.com")
        self.assertIsNone(res.data["membership_status"])
        self.assertFalse(res.data["is_owner"])

    def test_finds_by_phone_in_any_form(self):
        for typed in ("09121234567", "9121234567", "+98 912 123 4567", "00989121234567", "۰۹۱۲۱۲۳۴۵۶۷"):
            with self.subTest(typed=typed):
                res = self.lookup(typed)
                self.assertTrue(res.data["found"])
                self.assertEqual(res.data["user"]["id"], str(self.person.id))
                self.assertEqual(res.data["user"]["contact"], "+98912***4567")

    def test_partial_input_finds_nobody(self):
        self.assertFalse(self.lookup("reza.ahmadi@example").data["found"])
        self.assertFalse(self.lookup("912123456").data["found"])

    def test_not_a_phone_or_email_is_rejected(self):
        res = self.lookup("Reza")
        self.assertEqual(res.status_code, 400)

    def test_reports_existing_membership_and_owner(self):
        StaffMembership.objects.create(
            user=self.person, tenant=self.tenant, status=StaffMembershipStatus.ACTIVE
        )
        self.assertEqual(self.lookup("09121234567").data["membership_status"], "active")
        self.assertTrue(self.lookup(self.owner_user.email).data["is_owner"])

    def test_needs_staff_manage(self):
        outsider = make_user()
        self.client.force_authenticate(user=outsider)
        self.assertEqual(self.lookup("09121234567").status_code, 403)


class StaffInviteWithRoleTests(TestCase):
    def setUp(self):
        self.owner_user, self.tenant = make_tenant()
        self.person = make_user()
        self.branch = Branch.objects.create(tenant=self.tenant, name="Vanak")
        self.waiter = Role.objects.get(slug="waiter")
        self.url = f"/api/authorization/tenants/{self.tenant.id}/staff-memberships/"
        self.client = APIClient()
        self.client.force_authenticate(user=self.owner_user)

    def test_invite_creates_membership_and_first_role(self):
        res = self.client.post(
            self.url,
            {
                "user": str(self.person.id),
                "role_id": str(self.waiter.id),
                "location_ids": [str(self.branch.id)],
                "all_locations": False,
                "mode": "manage",
                "valid_from": "2026-12-14T09:00:00Z",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        membership = StaffMembership.objects.get(tenant=self.tenant, user=self.person)
        assignment = StaffAssignment.objects.get(membership=membership)
        self.assertEqual(assignment.role_id, self.waiter.id)
        self.assertNotEqual(assignment.status, AssignmentStatus.REVOKED)

    def test_bad_role_scope_creates_nothing(self):
        res = self.client.post(
            self.url,
            {"user": str(self.person.id), "role_id": str(self.waiter.id), "all_locations": False, "location_ids": []},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertFalse(StaffMembership.objects.filter(tenant=self.tenant, user=self.person).exists())

    def test_invite_without_role_still_works(self):
        res = self.client.post(self.url, {"user": str(self.person.id)}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertFalse(StaffAssignment.objects.filter(membership__user=self.person).exists())

    def test_unknown_user_id_is_rejected(self):
        res = self.client.post(self.url, {"user": str(uuid.uuid4())}, format="json")
        self.assertEqual(res.status_code, 400)
