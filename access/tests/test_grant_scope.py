"""Nobody hands out more than they have, further than they reach, or to themselves."""
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from access.models import Permission, PermissionOverride, RolePermission, StaffAssignment, StaffMembership
from access.services.grant_scope import MAY_ALSO_GIVE
from access.services.rbac_bll import rbac_bll
from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership, make_tenant, make_user


class GrantCase(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant()
        self.a, self.b = make_branch(self.tenant), make_branch(self.tenant)
        self.root = make_user(is_superuser=True)
        self.manager, self.managers_role = self.staff("manager", self.a)
        self.boss, _ = self.staff("manager", None)  # manager of all branches
        self.admin, _ = self.staff("admin", None)
        self.keeper, _ = self.staff("storekeeper", self.a)
        self.waiter, self.waiters_role = self.staff("waiter", self.a)
        self.outsider, _ = make_tenant()
        self.new = make_membership(user=make_user(), tenant=self.tenant)

    def staff(self, role, *branches, **kw):
        user = make_user()
        branches = [b.pk for b in branches if b]
        return user, create_canonical_assignment(
            membership=make_membership(user=user, tenant=self.tenant), role=get_role(role),
            branch_ids=branches, all_locations=not branches, **kw)

    def call(self, user, method, path, body=None):
        client = APIClient()
        client.force_authenticate(user)
        return getattr(client, method)(f"/api/authorization/tenants/{self.tenant.pk}/{path}", body, format="json")

    def give(self, user, role, *branches, to=None):
        return self.call(user, "post", "staff-assignments/", {
            "membership_id": str((to or self.new).pk), "role_id": str(get_role(role).pk),
            "location_ids": [str(b.pk) for b in branches], "all_locations": not branches})

    def change(self, user, assignment, **body):
        return self.call(user, "patch", f"staff-assignments/{assignment.pk}/", body)

    def extra(self, user, slug, to, effect="allow"):
        return self.call(user, "post", f"memberships/{to.pk}/permission-overrides/",
                         {"permission_id": str(Permission.objects.get(slug=slug).pk), "effect": effect})

    def refused(self, res, code="grant_not_allowed"):
        self.assertEqual((res.status_code, res.json()["error"]["code"]), (403, code), res.content)

    def done(self, res, status=201):
        self.assertEqual(res.status_code, status, res.content)


class RoleGrantTests(GrantCase):
    def test_owner_and_superuser_give_any_role_anywhere(self):
        for user in (self.owner, self.root):
            for role in ("manager", "inventory_manager", "storekeeper", "marketing", "cashier"):
                to = make_membership(user=make_user(), tenant=self.tenant)
                self.done(self.give(user, role, to=to))
        self.done(self.give(self.root, "admin"))

    def test_a_branch_manager_staffs_their_own_branch(self):
        for role in ("manager", "cashier", "waiter", "kitchen", "marketing", "support", "storekeeper"):
            to = make_membership(user=make_user(), tenant=self.tenant)
            self.done(self.give(self.manager, role, self.a, to=to))

    def test_but_no_other_branch(self):
        for role in ("waiter", "manager", "storekeeper"):
            self.refused(self.give(self.manager, role, self.b))
            self.refused(self.give(self.manager, role, self.a, self.b))
            self.refused(self.give(self.manager, role))  # all branches
        self.assertFalse(StaffAssignment.objects.filter(membership=self.new).exists())

    def test_and_no_role_above_their_own(self):
        self.refused(self.give(self.manager, "inventory_manager", self.a))
        self.refused(self.give(self.manager, "admin", self.a), "admin_role_access_denied")
        self.refused(self.give(self.boss, "inventory_manager"))

    def test_a_manager_of_all_branches(self):
        self.done(self.give(self.boss, "waiter"))
        self.done(self.give(self.boss, "cashier", self.b))

    def test_the_admin_role(self):
        self.done(self.give(self.admin, "inventory_manager"))
        me = StaffMembership.objects.get(user=self.admin)
        self.refused(self.give(self.admin, "inventory_manager", to=me))

    def test_nobody_gives_themselves_a_role(self):
        me = StaffMembership.objects.get(user=self.manager)
        for role in ("inventory_manager", "waiter"):
            self.refused(self.give(self.manager, role, self.a, to=me))
        self.refused(self.change(self.manager, self.managers_role, all_locations=True, location_ids=[]))
        self.refused(self.change(self.manager, self.managers_role, role_id=str(get_role("inventory_manager").pk)))
        self.refused(self.change(self.manager, self.managers_role, valid_until=None))
        self.managers_role.refresh_from_db()
        self.assertEqual((self.managers_role.role.slug, self.managers_role.all_locations), ("manager", False))

    def test_people_without_the_right_to_manage_staff(self):
        for user in (self.keeper, self.waiter, self.outsider, make_user()):
            self.assertEqual(self.give(user, "waiter", self.a).status_code, 403)
            self.assertEqual(self.extra(user, "orders.view", self.new).status_code, 403)
            self.assertEqual(self.change(user, self.waiters_role, all_locations=True, location_ids=[]).status_code, 403)

    def test_a_storekeeper_who_may_manage_staff_gives_only_what_they_hold(self):
        PermissionOverride.objects.create(
            membership=StaffMembership.objects.get(user=self.keeper), effect="allow", created_by=self.owner,
            permission=Permission.objects.get(slug="staff.manage"))
        self.done(self.give(self.keeper, "storekeeper", self.a))
        to = make_membership(user=make_user(), tenant=self.tenant)
        for role in ("waiter", "manager", "inventory_manager"):
            self.refused(self.give(self.keeper, role, self.a, to=to))
        self.refused(self.give(self.keeper, "storekeeper", self.b, to=to))

    def test_a_denied_permission_cannot_be_given(self):
        PermissionOverride.objects.create(
            membership=StaffMembership.objects.get(user=self.manager), effect="deny", created_by=self.owner,
            permission=Permission.objects.get(slug="payments.refund"))
        self.refused(self.give(self.manager, "cashier", self.a))
        self.done(self.give(self.manager, "waiter", self.a))

    def test_ended_future_and_read_only_roles_give_nothing(self):
        now, day = timezone.now(), timedelta(days=1)
        for change in ({"valid_until": now - day}, {"valid_from": now + day}, {"mode": "read"}):
            user, role = self.staff("manager", self.a)
            StaffAssignment.objects.filter(pk=role.pk).update(**change)
            self.refused(self.give(user, "waiter", self.a))

    def test_two_roles_do_not_add_up_across_branches(self):
        """Managing A and serving in B is not managing B."""
        user, _ = self.staff("manager", self.a)
        create_canonical_assignment(membership=StaffMembership.objects.get(user=user), role=get_role("waiter"), branch=self.b)
        self.refused(self.give(user, "waiter", self.b))
        self.done(self.give(user, "waiter", self.a))

    def test_the_exceptions_are_exact(self):
        """What a manager may give beyond their own rights is listed one by one:
        a permission added to a role later is not covered silently."""
        for giver, roles in MAY_ALSO_GIVE.items():
            own = set(rbac_bll.get_permissions_for_role_slug(giver))
            for role, listed in roles.items():
                self.assertEqual(set(rbac_bll.get_permissions_for_role_slug(role)) - own, set(listed))
        RolePermission.objects.create(role=get_role("waiter"), permission=Permission.objects.get(slug="billing.manage"))
        self.refused(self.give(self.manager, "waiter", self.a))


class ChangeAndRemoveTests(GrantCase):
    def test_a_manager_changes_and_revokes_in_their_branch(self):
        self.done(self.change(self.manager, self.waiters_role, role_id=str(get_role("kitchen").pk)), 200)
        self.done(self.call(self.manager, "delete", f"staff-assignments/{self.waiters_role.pk}/"), 200)

    def test_not_wider_or_higher(self):
        self.refused(self.change(self.manager, self.waiters_role, all_locations=True, location_ids=[]))
        self.refused(self.change(self.manager, self.waiters_role, location_ids=[str(self.a.pk), str(self.b.pk)]))
        self.refused(self.change(self.manager, self.waiters_role, role_id=str(get_role("inventory_manager").pk)))

    def test_not_someone_from_another_branch_or_above(self):
        _, far = self.staff("waiter", self.b)
        _, both = self.staff("waiter", self.a, self.b)
        _, above = self.staff("inventory_manager", self.a)
        for assignment in (far, both, above, StaffAssignment.objects.get(membership__user=self.boss)):
            self.refused(self.change(self.manager, assignment, location_ids=[str(self.a.pk)], all_locations=False))
            self.refused(self.call(self.manager, "delete", f"staff-assignments/{assignment.pk}/"))
            person = f"staff-memberships/{assignment.membership_id}/"
            self.refused(self.call(self.manager, "patch", person, {"status": "suspended"}))
            self.refused(self.call(self.manager, "delete", person + "remove/"))
            assignment.refresh_from_db()
            self.assertEqual((assignment.status, assignment.membership.status), ("active", "active"))

    def test_people_of_their_own_branch(self):
        person = f"staff-memberships/{self.waiters_role.membership_id}/"
        self.done(self.call(self.manager, "patch", person, {"status": "suspended"}), 200)
        self.done(self.call(self.manager, "patch", person, {"status": "active"}), 200)
        self.done(self.call(self.manager, "delete", person + "remove/"), 200)

    def test_an_invitation_with_a_role_follows_the_same_rule(self):
        def invite(user, role, *branches):
            person = make_user()
            res = self.call(user, "post", "staff-memberships/", {
                "user": str(person.pk), "role_id": str(get_role(role).pk),
                "location_ids": [str(b.pk) for b in branches], "all_locations": not branches})
            return res, StaffMembership.objects.filter(user=person).exists()

        for args in (("waiter", self.b), ("waiter",), ("inventory_manager", self.a)):
            res, made = invite(self.manager, *args)
            self.refused(res)
            self.assertFalse(made)  # no half invitation either
        self.assertEqual(invite(self.manager, "waiter", self.a)[0].status_code, 201)
        self.assertEqual(invite(self.owner, "inventory_manager")[0].status_code, 201)


class ExtraPermissionTests(GrantCase):
    def held(self, user, slug, branch=None):
        cache.clear()
        return slug in rbac_bll.resolve_effective_permission_slugs(
            user=user, tenant=self.tenant, branch_id=branch and branch.pk)

    def test_within_the_branch(self):
        person = self.waiters_role.membership
        self.done(self.extra(self.manager, "inventory.view_cost", person))
        self.assertTrue(self.held(self.waiter, "inventory.view_cost", self.a))
        self.assertFalse(self.held(self.waiter, "inventory.view_cost", self.b))

    def test_not_to_people_of_other_branches(self):
        for branches in ((self.b,), (self.a, self.b), ()):
            _, role = self.staff("storekeeper", *branches)
            self.refused(self.extra(self.manager, "inventory.view_cost", role.membership))
        self.refused(self.extra(self.manager, "inventory.view_cost", self.new))  # may work anywhere later
        self.done(self.extra(self.owner, "inventory.view_cost", self.new))

    def test_not_what_they_do_not_hold(self):
        person = self.waiters_role.membership
        for slug in ("inventory.correct_cost", "payments.refund", "tenant.manage"):
            self.refused(self.extra(self.manager, slug, person))
        for user in (self.owner, self.root):
            self.refused(self.extra(user, "rbac.manage_roles", person), "permission_denied")

    def test_not_to_themselves(self):
        me = StaffMembership.objects.get(user=self.manager)
        self.refused(self.extra(self.manager, "staff.view", me))
        row = PermissionOverride.objects.create(membership=me, effect="deny", created_by=self.owner,
                                                permission=Permission.objects.get(slug="inventory.view_cost"))
        path = f"memberships/{me.pk}/permission-overrides/{row.pk}/"
        self.refused(self.call(self.manager, "delete", path))
        self.refused(self.call(self.manager, "patch", path, {"effect": "allow"}))

    def test_lifting_a_refusal_is_giving(self):
        cashier, role = self.staff("cashier", self.a)
        row = PermissionOverride.objects.create(membership=role.membership, effect="deny", created_by=self.owner,
                                                permission=Permission.objects.get(slug="payments.refund"))
        path = f"memberships/{role.membership_id}/permission-overrides/{row.pk}/"
        self.refused(self.call(self.manager, "delete", path))
        self.assertFalse(self.held(cashier, "payments.refund", self.a))
        self.done(self.call(self.owner, "delete", path), 204)
        self.assertTrue(self.held(cashier, "payments.refund", self.a))

    def test_an_extra_permission_does_not_outlive_the_branch(self):
        self.done(self.extra(self.owner, "orders.delete", self.waiters_role.membership))
        self.done(self.call(
            self.owner, "delete", f"staff-assignments/{self.waiters_role.pk}/"), 200)
        self.assertFalse(self.held(self.waiter, "orders.delete", self.a))
