"""Managers who work together get no further than one of them alone."""
import itertools

from django.contrib.admin.sites import site
from django.core.cache import cache
from django.db import connection
from django.test import RequestFactory, TransactionTestCase
from unittest import skipUnless

from access.models import BranchPermission, Permission, PermissionAudit, PermissionOverride, Role, RolePermission, StaffAssignment, StaffMembership
from access.services.grant_scope import OWN_SETTINGS
from access.services.rbac_bll import rbac_bll
from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership, make_tenant, make_user
from access.tests.test_grant_scope import GrantCase

REFUND = "payments.refund"
ROLES = ("manager", "cashier", "waiter", "kitchen", "marketing", "support", "storekeeper", "inventory_manager", "admin")


class ChainCase(GrantCase):
    def setUp(self):
        super().setUp()
        self.manager2, self.role2 = self.staff("manager", self.a)
        self.manager_b, self.role_b = self.staff("manager", self.b)

    def member(self, user):
        return StaffMembership.objects.get(user=user, tenant=self.tenant)

    def may(self, user, branch=None):
        cache.clear()
        return rbac_bll.resolve_effective_permission_slugs(user=user, tenant=self.tenant, branch_id=branch and branch.pk)

    def refunds_at(self, user, *branches, by=None):
        for branch in branches:
            BranchPermission.objects.create(membership=self.member(user), branch=branch, created_by=by or self.owner,
                                            permission=Permission.objects.get(slug=REFUND))

    def refund(self, by, to, branch, allowed=True):
        return self.call(by, "put", f"memberships/{to.pk}/branch-permissions/",
                         {"permission": REFUND, "branch_id": str(branch.pk), "allowed": allowed})

    def by_name(self, user, slug, by=None, effect="allow"):
        return PermissionOverride.objects.create(membership=self.member(user), effect=effect, created_by=by or self.owner,
                                                 permission=Permission.objects.get(slug=slug))

    def everything(self, users):
        return {(u.pk, b.pk): self.may(u, b) - OWN_SETTINGS for u in users for b in (self.a, self.b)}


class ChainTests(ChainCase):
    def test_two_managers(self):
        """The reported chain: A makes B a manager, B gives A the cashier role."""
        before = self.may(self.manager, self.a)
        self.done(self.give(self.manager, "manager", self.a, to=self.new))
        for role in ("marketing", "inventory_manager"):
            self.refused(self.give(self.new.user, role, self.a, to=self.member(self.manager)))
        self.done(self.give(self.new.user, "cashier", self.a, to=self.member(self.manager)))  # adds nothing
        self.assertEqual(self.may(self.manager, self.a), before)
        self.assertNotIn(REFUND, before)

    def test_five_steps_and_back_to_the_first(self):
        chain, before = [self.manager], self.may(self.manager, self.a)
        for _ in range(4):
            to = make_membership(user=make_user(), tenant=self.tenant)
            self.done(self.give(chain[-1], "manager", self.a, to=to))
            chain.append(to.user)
        last, first = chain[-1], self.member(self.manager)
        for role in ("marketing", "inventory_manager"):
            self.refused(self.give(last, role, self.a, to=first))
        self.refused(self.refund(last, first, self.a))
        for slug in ("analytics.view", "loyalty.manage", "inventory.correct_cost"):
            self.refused(self.extra(last, slug, first))
        self.refused(self.give(last, "kitchen", self.b, to=first))
        for user in chain:
            self.assertEqual(self.may(user, self.a), before)
            self.assertFalse(self.may(user, self.b))

    def test_every_attempt_of_a_circle_of_managers(self):
        """Whatever they try on each other, round after round, nobody gains."""
        people = [self.manager, self.manager2, self.manager_b]
        before = self.everything(people)
        slugs = ("analytics.export", "promotions.manage", "inventory.correct_cost", "billing.manage", "tenant.manage",
                 "inventory.view_cost", "staff.manage")
        for _ in range(2):
            for giver, taker in itertools.permutations(people, 2):
                for role in ROLES:
                    for where in ((self.a,), (self.b,), (self.a, self.b), ()):
                        self.give(giver, role, *where, to=self.member(taker))
                for slug in slugs:
                    self.extra(giver, slug, self.member(taker))
                for where in (self.a, self.b):
                    self.refused(self.refund(giver, self.member(taker), where))
        self.assertEqual(self.everything(people), before)

    def test_two_branches_are_not_put_together(self):
        a, b = self.member(self.manager), self.member(self.manager_b)
        for role in ("kitchen", "waiter"):
            self.refused(self.give(self.manager, role, self.a, to=b))
            self.refused(self.give(self.manager_b, role, self.b, to=a))
        self.refused(self.change(self.manager, self.role_b, location_ids=[str(self.a.pk), str(self.b.pk)]))
        self.done(self.give(self.boss, "waiter", self.b, to=a))  # one person who has both may

    def test_nor_by_leaving_and_coming_back(self):
        """A gives up their role, is hired in B, and is made manager in A again."""
        me = self.member(self.manager)
        self.done(self.call(self.manager, "delete", f"staff-assignments/{self.managers_role.pk}/"), 200)
        self.done(self.give(self.manager_b, "waiter", self.b, to=me))
        self.refused(self.give(self.manager2, "manager", self.a, to=me))
        self.done(self.give(self.owner, "manager", self.a, to=me))

    def test_a_right_for_own_use_is_not_passed_on(self):
        """The owner gave A refunds, and B the marketing role: neither can hand it over."""
        self.refunds_at(self.manager, self.a)
        create_canonical_assignment(membership=self.member(self.manager), role=get_role("marketing"), branch=self.a,
                                    granted_by=self.owner)
        self.assertIn(REFUND, self.may(self.manager, self.a))
        for to in (self.member(self.manager2), self.waiters_role.membership):
            self.refused(self.refund(self.manager, to, self.a))
            self.refused(self.extra(self.manager, "loyalty.manage", to))
            self.refused(self.give(self.manager, "marketing", self.a, to=to))

    def test_a_go_between_with_money_rights(self):
        """Somebody the owner trusts with money is not made a manager by a manager,
        who would then hold both."""
        _, chief = self.staff("inventory_manager", self.a)
        _, marketing = self.staff("marketing", self.a)
        for assignment in (chief, marketing):
            self.refused(self.give(self.manager, "manager", self.a, to=assignment.membership))
            self.refused(self.extra(self.manager, "staff.manage", assignment.membership))
        self.refunds_at(self.waiter, self.a)
        self.refused(self.give(self.manager, "manager", self.a, to=self.member(self.waiter)))
        self.refused(self.extra(self.manager, "staff.manage", self.member(self.waiter)))

    def test_managing_staff_counts_only_from_the_owner(self):
        keeper = self.member(self.keeper)
        self.done(self.extra(self.manager, "staff.manage", keeper))
        self.refused(self.give(self.keeper, "storekeeper", self.a))
        PermissionOverride.objects.filter(membership=keeper).delete()
        self.done(self.extra(self.owner, "staff.manage", keeper))
        self.done(self.give(self.keeper, "storekeeper", self.a))
        self.refused(self.extra(self.keeper, "staff.manage", self.new))

    def test_refunds_come_from_the_owner_only(self):
        person = self.waiters_role.membership
        for user in (self.manager, self.boss, self.manager_b, self.keeper, self.admin):
            self.assertEqual(self.refund(user, person, self.a).status_code, 403)
        self.done(self.refund(self.owner, person, self.a), 200)

    def test_an_extra_permission_does_not_travel_to_another_branch(self):
        self.by_name(self.waiter, "loyalty.manage")
        me = self.member(self.waiter)
        self.refused(self.give(self.manager_b, "kitchen", self.b, to=me))
        self.assertNotIn("loyalty.manage", self.may(self.waiter, self.b))
        self.done(self.change(self.manager, self.waiters_role, role_id=str(get_role("kitchen").pk)), 200)  # same branch
        self.done(self.give(self.owner, "waiter", self.b, to=me))


class UndoTests(ChainCase):
    """What the owner took away stays away."""

    def test_a_refusal_is_not_lifted_by_a_colleague(self):
        row = self.by_name(self.manager, "orders.cancel", effect="deny")
        path = f"memberships/{row.membership_id}/permission-overrides/{row.pk}/"
        for effect in ("deny", "allow"):  # taking it over first does not work either
            self.refused(self.call(self.manager2, "patch", path, {"effect": effect}))
        self.refused(self.call(self.manager2, "delete", path))
        self.done(self.call(self.owner, "delete", path), 204)

    def test_nor_by_removing_and_inviting_again(self):
        self.by_name(self.manager, "orders.cancel", effect="deny")
        self.refunds_at(self.manager, self.a)
        me = self.member(self.manager)
        self.done(self.call(self.manager2, "delete", f"staff-memberships/{me.pk}/remove/"), 200)
        self.done(self.call(self.manager2, "post", "staff-memberships/", {
            "user": str(self.manager.pk), "status": "active", "role_id": str(get_role("manager").pk),
            "location_ids": [str(self.a.pk)], "all_locations": False}))
        now = self.may(self.manager, self.a)
        self.assertNotIn("orders.cancel", now)
        self.assertNotIn(REFUND, now)
        self.done(self.call(self.owner, "delete", f"staff-memberships/{me.pk}/remove/"), 200)
        self.assertFalse(PermissionOverride.objects.filter(membership=me).exists())  # the owner clears it

    def test_a_suspension_by_the_owner(self):
        person = f"staff-memberships/{self.role2.membership_id}/"
        self.done(self.call(self.owner, "patch", person, {"status": "suspended"}), 200)
        self.refused(self.call(self.manager, "patch", person, {"status": "active"}))
        self.refused(self.call(self.manager, "delete", person + "remove/"))
        self.done(self.call(self.owner, "patch", person, {"status": "active"}), 200)

    def test_activating_gives_back_only_what_they_may_give(self):
        self.refunds_at(self.waiter, self.a)
        person = f"staff-memberships/{self.waiters_role.membership_id}/"
        self.done(self.call(self.manager, "patch", person, {"status": "suspended"}), 200)
        self.assertFalse(self.may(self.waiter, self.a))
        self.refused(self.call(self.manager, "patch", person, {"status": "active"}))
        self.done(self.call(self.owner, "patch", person, {"status": "active"}), 200)

    def test_a_manager_who_lost_the_role_gives_nothing_more(self):
        self.done(self.give(self.manager, "waiter", self.a))
        self.done(self.call(self.owner, "delete", f"staff-assignments/{self.managers_role.pk}/"), 200)
        to = make_membership(user=make_user(), tenant=self.tenant)
        self.assertEqual(self.give(self.manager, "waiter", self.a, to=to).status_code, 403)
        self.assertEqual(self.extra(self.manager, "orders.view", to).status_code, 403)


class AuditTests(ChainCase):
    def last(self, action):
        return PermissionAudit.objects.filter(action=action).order_by("-created_at").first()

    def test_giving_changing_and_taking_away(self):
        res = self.give(self.manager, "waiter", self.a)
        row = self.last("assignment.created")
        self.assertEqual((row.actor, row.membership, row.metadata["given_as"]), (self.manager, self.new, "manager"))
        self.assertEqual(row.metadata["new_value"]["branch_ids"], [str(self.a.pk)])
        self.done(res)
        assignment = StaffAssignment.objects.get(membership=self.new)
        self.done(self.change(self.owner, assignment, location_ids=[str(self.a.pk), str(self.b.pk)]), 200)
        meta = self.last("assignment.updated").metadata
        self.assertEqual((meta["given_as"], len(meta["old_value"]["branch_ids"]), len(meta["new_value"]["branch_ids"])), ("owner", 1, 2))
        self.done(self.call(self.owner, "delete", f"staff-assignments/{assignment.pk}/"), 200)
        meta = self.last("assignment.revoked").metadata
        self.assertEqual((len(meta["old_value"]["branch_ids"]), meta["new_value"]["status"]), (2, "revoked"))

    def test_extra_permissions_and_who_they_come_from(self):
        res = self.extra(self.owner, "billing.manage", self.member(self.waiter))
        path = f"memberships/{self.member(self.waiter).pk}/permission-overrides/{res.json()['id']}/"
        self.done(self.call(self.manager, "patch", path, {"effect": "deny"}), 200)
        self.assertEqual(PermissionOverride.objects.get().created_by, self.manager)
        meta = self.last("override.updated").metadata
        self.assertEqual((meta["given_as"], meta["old_value"]["effect"], meta["new_value"]["effect"]), ("manager", "allow", "deny"))
        self.refused(self.call(self.manager, "patch", path, {"effect": "allow"}))

    def test_people(self):
        person = make_user()
        self.done(self.call(self.manager, "post", "staff-memberships/", {"user": str(person.pk)}))
        self.assertEqual(self.last("membership.added").actor, self.manager)
        path = f"staff-memberships/{self.waiters_role.membership_id}/"
        self.done(self.call(self.manager, "patch", path, {"status": "suspended"}), 200)
        self.assertEqual(self.last("membership.status_changed").metadata["new_value"], {"status": "suspended"})


class AdminSiteTests(ChainCase):
    def test_role_definitions_are_for_superusers(self):
        helper = make_user(is_staff=True)
        from django.contrib.auth.models import Permission as DjangoPermission

        helper.user_permissions.set(DjangoPermission.objects.filter(content_type__app_label="access"))
        for user, allowed in ((helper, False), (self.root, True)):
            request = RequestFactory().get("/")
            request.user = type(user).objects.get(pk=user.pk)
            for model in (Role, RolePermission, Permission):
                page = site._registry[model]
                self.assertEqual([page.has_add_permission(request), page.has_change_permission(request),
                                  page.has_delete_permission(request)], [allowed] * 3)
                self.assertTrue(page.has_view_permission(request))

    def test_changing_a_role_is_recorded(self):
        self.root.is_staff = True
        self.root.save()
        self.client.force_login(self.root)
        row = RolePermission.objects.get(role__slug="waiter", permission__slug="orders.edit")
        self.assertEqual(self.client.post(f"/admin/access/rolepermission/{row.pk}/delete/", {"post": "yes"}).status_code, 302)
        entry = PermissionAudit.objects.filter(action="role.permissions_changed").first()
        self.assertEqual((entry.actor, entry.metadata["role_slug"]), (self.root, "waiter"))


@skipUnless(connection.vendor == "postgresql", "needs real row locks")
class SameMomentTests(TransactionTestCase):
    serialized_rollback = True  # the seeded roles

    from orders.tests.test_payments_concurrency import SameMomentTests as _Orders

    together, poster = _Orders.together, _Orders.poster
    del _Orders

    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant()
        self.a, self.b = make_branch(self.tenant), make_branch(self.tenant)

    def person(self, role=None, *branches):
        user = make_user()
        member = make_membership(user=user, tenant=self.tenant)
        return user, member, role and create_canonical_assignment(
            membership=member, role=get_role(role), branch_ids=[b.pk for b in branches])

    def url(self, path):
        return f"/api/authorization/tenants/{self.tenant.pk}/{path}"

    def giving(self, user, role, branch, to):
        return self.poster(user, self.url("staff-assignments/"), {
            "membership_id": str(to.pk), "role_id": str(get_role(role).pk), "location_ids": [str(branch.pk)], "all_locations": False})

    def revoking(self, assignment):
        def call():
            from rest_framework.test import APIClient

            client = APIClient()
            client.force_authenticate(self.owner)
            return client.delete(self.url(f"staff-assignments/{assignment.pk}/")).status_code

        return call

    def test_giving_while_losing_the_right_to(self):
        for _ in range(6):
            manager, member, role = self.person("manager", self.a)
            _, new, _ = self.person()
            gave, revoked = self.together(self.giving(manager, "waiter", self.a, new), self.revoking(role))
            self.assertEqual(revoked, 200)
            self.assertIn(gave, (201, 403))
            self.assertEqual(StaffAssignment.objects.filter(membership=new).exists(), gave == 201)
            log = list(PermissionAudit.objects.filter(membership__in=[member, new], action__startswith="assignment.")
                       .order_by("created_at").values_list("action", flat=True))
            self.assertEqual(log, ["assignment.created", "assignment.revoked"] if gave == 201 else ["assignment.revoked"])

    def test_two_managers_of_two_branches_hire_the_same_person(self):
        """Only one of them can have come first; together they make no manager of both."""
        for _ in range(6):
            one, _, _ = self.person("manager", self.a)
            two, _, _ = self.person("manager", self.b)
            _, new, _ = self.person()
            codes = self.together(self.giving(one, "manager", self.a, new), self.giving(two, "waiter", self.b, new))
            self.assertEqual(sorted(codes), [201, 403])
            self.assertEqual(StaffAssignment.objects.filter(membership=new).count(), 1)

    def test_giving_to_each_other(self):
        one, m1, _ = self.person("manager", self.a)
        two, m2, _ = self.person("manager", self.b)
        self.assertEqual(self.together(self.giving(one, "waiter", self.a, m2), self.giving(two, "waiter", self.b, m1)), [403, 403])

    def test_the_same_permission_twice_and_its_removal(self):
        _, member, _ = self.person("waiter", self.a)
        body = {"permission_id": str(Permission.objects.get(slug="loyalty.manage").pk), "effect": "allow"}
        give = self.poster(self.owner, self.url(f"memberships/{member.pk}/permission-overrides/"), body)
        self.assertEqual(sorted(self.together(give, give, give)), [201, 400, 400])
        self.assertEqual(PermissionAudit.objects.filter(action="override.created").count(), 1)

    def test_refunds_at_a_branch_while_leaving_it(self):
        """Whichever comes first, nothing is left behind for when they come back."""
        from rest_framework.test import APIClient

        for _ in range(6):
            _, member, role = self.person("waiter", self.a)

            def give():
                client = APIClient()
                client.force_authenticate(self.owner)
                return client.put(self.url(f"memberships/{member.pk}/branch-permissions/"), {
                    "permission": REFUND, "branch_id": str(self.a.pk), "allowed": True}, format="json").status_code

            codes = self.together(give, give, self.revoking(role))
            self.assertEqual(codes[2], 200)
            self.assertTrue(set(codes[:2]) <= {200, 400}, codes)
            self.assertFalse(BranchPermission.objects.filter(membership=member).exists())
