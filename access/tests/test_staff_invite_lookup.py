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


class InviteLifecycleTests(TestCase):
    """Console side: list, resend, cancel. Invitee side: see, accept, decline."""

    def setUp(self):
        cache.clear()
        self.owner_user, self.tenant = make_tenant(name="Cafe Vanak")
        self.person = make_user(first_name="Reza", last_name="Ahmadi")
        self.branch = Branch.objects.create(tenant=self.tenant, name="Vanak")
        self.waiter = Role.objects.get(slug="waiter")
        self.base = f"/api/authorization/tenants/{self.tenant.id}/staff-memberships/"
        self.owner = APIClient()
        self.owner.force_authenticate(user=self.owner_user)
        self.invitee = APIClient()
        self.invitee.force_authenticate(user=self.person)
        res = self.owner.post(
            self.base,
            {
                "user": str(self.person.id),
                "role_id": str(self.waiter.id),
                "location_ids": [str(self.branch.id)],
                "all_locations": False,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201, res.data)
        self.membership_id = res.data["id"]

    def _results(self, res):
        return res.data["results"] if isinstance(res.data, dict) else res.data

    def test_status_filter_lists_only_pending(self):
        active_user = make_user()
        StaffMembership.objects.create(user=active_user, tenant=self.tenant, status=StaffMembershipStatus.ACTIVE)
        rows = self._results(self.owner.get(self.base, {"status": "pending"}))
        self.assertEqual([r["id"] for r in rows], [self.membership_id])

    def test_resend_pending_once_a_minute(self):
        url = f"{self.base}{self.membership_id}/resend/"
        self.assertEqual(self.owner.post(url).status_code, 200)
        self.assertEqual(self.owner.post(url).status_code, 400)

    def test_resend_refuses_active_member(self):
        StaffMembership.objects.filter(id=self.membership_id).update(status=StaffMembershipStatus.ACTIVE)
        self.assertEqual(self.owner.post(f"{self.base}{self.membership_id}/resend/").status_code, 400)

    def test_cancel_removes_the_invite_from_the_pending_list(self):
        res = self.owner.delete(f"{self.base}{self.membership_id}/remove/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self._results(self.owner.get(self.base, {"status": "pending"})), [])
        self.assertEqual(self.invitee.get("/api/authorization/my-invitations/").data, [])

    def test_invitee_sees_business_role_and_branches(self):
        res = self.invitee.get("/api/authorization/my-invitations/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.data), 1)
        row = res.data[0]
        self.assertEqual(row["business"]["name"], "Cafe Vanak")
        self.assertEqual(row["roles"][0]["slug"], "waiter")
        self.assertEqual(row["roles"][0]["locations"], ["Vanak"])

    def test_other_people_cannot_see_or_answer(self):
        stranger = APIClient()
        stranger.force_authenticate(user=make_user())
        self.assertEqual(stranger.get("/api/authorization/my-invitations/").data, [])
        res = stranger.post(f"/api/authorization/my-invitations/{self.membership_id}/accept/")
        self.assertEqual(res.status_code, 404)

    def test_accept_makes_membership_active(self):
        res = self.invitee.post(f"/api/authorization/my-invitations/{self.membership_id}/accept/")
        self.assertEqual(res.status_code, 200)
        m = StaffMembership.objects.get(id=self.membership_id)
        self.assertEqual(m.status, StaffMembershipStatus.ACTIVE)
        self.assertIsNotNone(m.joined_at)
        # Answered once; a second answer finds nothing pending.
        again = self.invitee.post(f"/api/authorization/my-invitations/{self.membership_id}/decline/")
        self.assertEqual(again.status_code, 404)

    def test_decline_closes_invite_and_revokes_role(self):
        res = self.invitee.post(f"/api/authorization/my-invitations/{self.membership_id}/decline/")
        self.assertEqual(res.status_code, 200)
        m = StaffMembership.objects.get(id=self.membership_id)
        self.assertEqual(m.status, StaffMembershipStatus.REMOVED)
        self.assertFalse(
            StaffAssignment.objects.filter(membership=m).exclude(status=AssignmentStatus.REVOKED).exists()
        )

    def test_reinvite_after_decline_waits_for_acceptance(self):
        self.invitee.post(f"/api/authorization/my-invitations/{self.membership_id}/decline/")
        res = self.owner.post(self.base, {"user": str(self.person.id)}, format="json")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data["status"], "pending")
