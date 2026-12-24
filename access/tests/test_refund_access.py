"""payments.refund is given to a person at a branch; what was there before waits for a decision."""
import json
from datetime import timedelta
from importlib import import_module
from io import StringIO
from unittest import skipUnless
from unittest.mock import Mock

from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from access.constants.rbac_seed import ROLE_PERMISSIONS
from access.models import (
    BranchPermission, Permission, PermissionAudit, PermissionOverride, RolePermission, StaffAssignment, StaffMembership,
)
from access.services import refund_access
from access.tests.helpers import create_canonical_assignment, get_role, make_branch, make_membership, make_tenant, make_user
from access.tests.test_grant_scope import GrantCase
from orders.services.payments import may_refund

REFUND = "payments.refund"
first = import_module("access.migrations.0023_branch_permission")
second = import_module("access.migrations.0024_refund_by_name")
on_postgres = skipUnless(connection.vendor == "postgresql", "the guard is a PostgreSQL trigger")


class Case(GrantCase):
    def setUp(self):
        super().setUp()
        self.refund = Permission.objects.get(slug=REFUND)

    def guard(self, state: str):
        if connection.vendor == "postgresql":
            with connection.cursor() as c:
                c.execute("SET CONSTRAINTS ALL IMMEDIATE")
                c.execute("SET CONSTRAINTS ALL DEFERRED")
                for table in ("role_permission", "permission_override"):
                    c.execute(f"ALTER TABLE {table} {state} TRIGGER refund_by_name")

    def as_before(self, *old_extras, roles=("cashier",)):
        """The state of a database that has not run 0024."""
        self.guard("DISABLE")
        for role in roles:
            RolePermission.objects.get_or_create(role=get_role(role), permission=self.refund)
        for user in old_extras:
            PermissionOverride.objects.create(
                membership=self.member(user), effect="allow", created_by=self.owner, permission=self.refund)

    def member(self, user):
        return StaffMembership.objects.get(user=user)

    def put(self, by, to, branch, allowed=True, tenant=None):
        from rest_framework.test import APIClient

        client = APIClient()
        client.force_authenticate(by)
        return client.put(f"/api/authorization/tenants/{(tenant or self.tenant).pk}/memberships/{to.pk}/branch-permissions/",
                          {"permission": REFUND, "branch_id": str(branch.pk), "allowed": allowed}, format="json")

    def can(self, user):
        return may_refund(user, self.a), may_refund(user, self.b)


class OneBranchTests(Case):
    def test_given_at_one_branch_only(self):
        both, role = self.staff("cashier", self.a, self.b)
        everywhere, _ = self.staff("cashier", None)
        for user in (both, everywhere):
            self.done(self.put(self.owner, self.member(user), self.a), 200)
            self.assertEqual(self.can(user), (True, False))
        self.assertFalse(may_refund(everywhere, make_branch(self.tenant)))  # nor at one that opens later
        self.done(self.put(self.owner, role.membership, self.a, allowed=False), 200)
        self.assertEqual(self.can(both), (False, False))
        actions = PermissionAudit.objects.filter(membership=role.membership).order_by("created_at")
        self.assertEqual([(a.action, a.metadata["branch_id"], a.metadata["given_as"]) for a in actions],
                         [(f"branch_permission.{x}", str(self.a.pk), "owner") for x in ("given", "ended")])

    def test_moving_to_another_branch_ends_it(self):
        cashier, role = self.staff("cashier", self.a)
        self.done(self.put(self.owner, role.membership, self.a), 200)
        self.done(self.change(self.owner, role, location_ids=[str(self.b.pk)]), 200)
        self.assertEqual(self.can(cashier), (False, False))
        self.done(self.change(self.owner, role, location_ids=[str(self.a.pk)]), 200)
        self.assertEqual(self.can(cashier), (False, False))  # and does not come back with them
        self.assertEqual(PermissionAudit.objects.get(action="branch_permission.ended").metadata["reason"],
                         "no longer works at this branch")

    def test_every_way_of_leaving_ends_it(self):
        for leave in ("revoke", "remove"):
            cashier, role = self.staff("cashier", self.a)
            self.done(self.put(self.owner, role.membership, self.a), 200)
            path = f"staff-assignments/{role.pk}/" if leave == "revoke" else f"staff-memberships/{role.membership_id}/remove/"
            self.done(self.call(self.manager, "delete", path), 200)
            self.assertFalse(BranchPermission.objects.filter(membership=role.membership).exists(), leave)

    def test_another_role_at_the_same_branch_keeps_it(self):
        cashier, role = self.staff("cashier", self.a)
        self.done(self.put(self.owner, role.membership, self.a), 200)
        self.done(self.change(self.owner, role, role_id=str(get_role("waiter").pk)), 200)
        self.assertEqual(self.can(cashier), (True, False))

    def test_the_end_date_counts_here(self):
        cashier, role = self.staff("cashier", self.a)
        self.done(self.put(self.owner, role.membership, self.a), 200)
        StaffAssignment.objects.filter(pk=role.pk).update(valid_until=timezone.now() - timedelta(days=1))
        self.assertEqual(self.can(cashier), (False, False))
        # A manager who prolongs the role does not bring back what they may not give.
        self.done(self.change(self.manager, role, valid_until=None), 200)
        self.assertEqual(self.can(cashier), (False, False))

    def test_only_where_they_work(self):
        cashier, role = self.staff("cashier", self.a)
        self.assertEqual(self.put(self.owner, role.membership, self.b).status_code, 400)
        self.assertEqual(self.put(self.owner, self.new, self.a).status_code, 400)  # no role at all
        self.done(self.call(self.owner, "patch", f"staff-memberships/{role.membership_id}/", {"status": "suspended"}), 200)
        self.assertEqual(self.put(self.owner, role.membership, self.a).status_code, 400)

    def test_owner_and_superuser_within_their_scope(self):
        cashier, role = self.staff("cashier", self.a)
        other_owner, other = make_tenant()
        far = make_branch(other)
        stranger = make_membership(user=make_user(), tenant=other)
        # The owner of one business: nobody and no branch of another one.
        self.assertIn(self.put(other_owner, role.membership, self.a).status_code, (403, 404))
        self.assertEqual(self.put(other_owner, role.membership, far, tenant=other).status_code, 404)
        self.assertEqual(self.put(self.owner, stranger, self.a).status_code, 404)
        self.assertIn(self.put(self.owner, role.membership, far).status_code, (400, 404))
        # A superuser: any business, but person and branch belong together.
        self.assertIn(self.put(self.root, role.membership, far).status_code, (400, 404))
        self.assertEqual(self.put(self.root, role.membership, self.b).status_code, 400)
        self.done(self.put(self.root, role.membership, self.a), 200)
        self.assertEqual(PermissionAudit.objects.get(action="branch_permission.given").metadata["given_as"], "superuser")
        self.root.is_active = False
        self.root.save()
        self.assertEqual(self.put(self.root, role.membership, self.a, allowed=False).status_code, 403)
        self.assertEqual(BranchPermission.objects.count(), 1)

    def test_the_admin_role_neither_has_nor_gives_it(self):
        admin, admins_role = self.staff("admin", self.a)
        cashier, role = self.staff("cashier", self.a)
        self.assertEqual((self.can(admin), self.can(self.admin)), ((False, False), (False, False)))
        # Given by name it counts like anybody's: one branch, own use only.
        self.done(self.put(self.owner, admins_role.membership, self.a), 200)
        self.assertEqual(self.can(admin), (True, False))
        for by in (admin, self.admin):
            self.assertEqual(self.put(by, role.membership, self.a).status_code, 403)
            self.assertEqual(self.put(by, self.member(by), self.a).status_code, 403)  # nor to themselves
            self.assertEqual(self.extra(by, REFUND, role.membership).status_code, 400)
        self.assertEqual(self.can(cashier), (False, False))
        # Nor do they decide the other way: taking away or refusing.
        self.done(self.put(self.owner, role.membership, self.a), 200)
        self.assertEqual(self.put(self.admin, role.membership, self.a, allowed=False).status_code, 403)
        self.assertEqual(self.extra(self.admin, REFUND, role.membership, "deny").status_code, 403)
        self.assertEqual(self.can(cashier), (True, False))
        self.done(self.put(self.owner, admins_role.membership, self.a, allowed=False), 200)
        self.assertEqual(self.can(admin), (False, False))

    def test_a_role_does_not_bring_it_whatever_is_in_the_table(self):
        self.as_before(roles=("cashier", "admin"))
        self.assertEqual((self.can(self.staff("cashier", self.a)[0]), self.can(self.admin)), ((False, False), (False, False)))
        self.assertEqual(self.can(self.owner), (True, True))

    def test_not_as_an_ordinary_extra_permission(self):
        cashier, role = self.staff("cashier", self.a)
        self.assertEqual(self.extra(self.owner, REFUND, role.membership).status_code, 400)
        self.as_before(cashier)  # written by an older version: does not count
        RolePermission.objects.filter(role__slug="cashier", permission=self.refund).delete()
        self.assertEqual(self.can(cashier), (False, False))

    def test_the_overview(self):
        _, role = self.staff("cashier", self.a, self.b)
        self.done(self.put(self.owner, role.membership, self.a), 200)
        path = f"memberships/{role.membership_id}/branch-permissions/"
        rows = {r["branch_id"]: r for r in self.call(self.owner, "get", path).json()}
        self.assertEqual({k: (r["allowed"], r["can_change"]) for k, r in rows.items()},
                         {str(self.a.pk): (True, True), str(self.b.pk): (False, True)})
        for viewer in (self.manager, self.admin):
            self.assertFalse(any(r["can_change"] for r in self.call(viewer, "get", path).json()))
        _, admin = self.staff("admin", self.a)
        row, = self.call(self.owner, "get", f"memberships/{admin.membership_id}/branch-permissions/").json()
        self.assertEqual((row["allowed"], row["can_change"]), (False, True))


class RolesTests(Case):
    def test_only_owning_the_business_brings_it(self):
        self.assertEqual({r for r, p in ROLE_PERMISSIONS.items() if REFUND in p}, {"owner"})
        self.assertEqual(set(RolePermission.objects.filter(permission=self.refund).values_list("role__slug", flat=True)),
                         {"owner"})

    def test_it_cannot_be_put_into_a_role(self):
        from access.services.role_bll import RoleBusinessLogicLayer
        from core.exceptions import GrantNotAllowedException

        for slug in ("cashier", "admin"):
            with self.assertRaises(ValidationError):
                RolePermission(role=get_role(slug), permission=self.refund).full_clean()
        role_bll, role = RoleBusinessLogicLayer(), get_role("cashier")
        type(role).objects.filter(pk=role.pk).update(system_role=False)
        for change in (lambda: role_bll.add_permissions(role_id=role.pk, permission_slugs=[REFUND], actor_id=self.root.pk, can_manage_roles=True),
                       lambda: role_bll.replace_role_permissions(role_id=role.pk, permission_ids=[self.refund.pk], actor_id=self.root.pk, can_manage_roles=True)):
            with self.assertRaises(GrantNotAllowedException):
                change()

    @on_postgres
    def test_the_database_refuses_it_from_any_version_of_the_code(self):
        for write in (
            lambda: RolePermission.objects.create(role=get_role("cashier"), permission=self.refund),
            lambda: RolePermission.objects.create(role=get_role("admin"), permission=self.refund),
            lambda: RolePermission.objects.filter(role__slug="cashier").first() and RolePermission.objects.filter(
                pk=RolePermission.objects.filter(role__slug="cashier").first().pk).update(permission=self.refund),
            lambda: PermissionOverride.objects.create(membership=self.member(self.waiter), permission=self.refund,
                                                      effect="allow", created_by=self.owner),
        ):
            with self.assertRaises(IntegrityError), transaction.atomic():
                write()
        row = PermissionOverride.objects.create(
            membership=self.member(self.waiter), permission=self.refund, effect="deny", created_by=self.owner)
        with self.assertRaises(IntegrityError), transaction.atomic():
            PermissionOverride.objects.filter(pk=row.pk).update(effect="allow")


class MovingTests(Case):
    """0024 and the command that prepares it."""

    def setUp(self):
        super().setUp()
        self.cashier, self.role = self.staff("cashier", self.a)

    def out(self, *args):
        out = StringIO()
        call_command("refund_access", *args, stdout=out, stderr=out)
        return out.getvalue()

    def rows(self, user):
        return [r for r in refund_access.people(self.tenant.pk) if r.membership_id == str(self.member(user).pk)]

    def forward(self):
        self.guard("ENABLE")
        second.take_out(apps, Mock(connection=Mock(vendor="none")))

    def key(self, role, branch=None):
        return f"{role.membership_id}/{branch.pk}" if branch else str(role.membership_id)

    def test_the_list_names_person_branch_source_and_reason(self):
        self.as_before(self.waiter)
        StaffAssignment.objects.filter(pk=self.role.pk).update(
            granted_by=self.manager, valid_until=timezone.now() - timedelta(days=3))
        both, both_role = self.staff("cashier", self.a, self.b)
        mine, = self.rows(self.cashier)
        self.assertEqual((mine.branch, mine.source, mine.can_refund, mine.indirect, mine.undecided), (self.a.name, "role", True, True, True))
        self.assertIn("staff:", mine.given_by)
        self.assertIn("ENDED", mine.reason)
        self.assertEqual({(r.branch, r.source, r.undecided) for r in self.rows(both)},
                         {(self.a.name, "role", True), (self.b.name, "role", True)})
        # An old extra permission no longer counts as such, so it waits for a decision too.
        old, = self.rows(self.waiter)
        self.assertEqual((old.source, old.given_by, old.undecided), ("by_name_everywhere", "owner", True))
        before = PermissionAudit.objects.count()
        text = self.out("--tenant", str(self.tenant.pk))
        self.assertIn("3 people undecided", text)
        self.assertNotIn(self.cashier.phone_number, text)
        self.assertEqual(json.loads(self.out("--tenant", str(self.tenant.pk), "--json"))[0]["source"], "owner")
        self.assertEqual((PermissionAudit.objects.count(), BranchPermission.objects.count()), (before, 0))

    def test_dates_and_statuses(self):
        self.as_before(self.waiter)
        given, ends = timezone.now() - timedelta(days=40), timezone.now() - timedelta(days=3)
        StaffAssignment.objects.filter(pk=self.role.pk).update(granted_at=given, valid_until=ends)
        mine, = self.rows(self.cashier)
        self.assertEqual((mine.role, mine.role_status, mine.member_status, mine.given_on, mine.ends_on),
                         ("cashier", "ended by date", "active", f"{given:%Y-%m-%d}", f"{ends:%Y-%m-%d}"))
        StaffAssignment.objects.filter(pk=self.role.pk).update(valid_until=None)
        self.assertEqual([(r.role_status, r.ends_on) for r in self.rows(self.cashier)], [("active", "")])
        today = f"{timezone.now():%Y-%m-%d}"
        self.assertEqual([r.given_on for r in self.rows(self.waiter)], [today])  # the extra permission's, not the role's
        self.done(self.put(self.owner, self.role.membership, self.a), 200)
        by_name = next(r for r in self.rows(self.cashier) if r.source == "by_name")
        self.assertEqual((by_name.given_on, by_name.given_by), (today, "owner"))
        StaffMembership.objects.filter(pk=self.role.membership_id).update(status="suspended")
        self.assertEqual({(r.member_status, r.can_refund, r.can_cancel) for r in self.rows(self.cashier)},
                         {("suspended", False, False)})

    def test_everybody_who_can_cancel_is_named(self):
        """Before 0024 cancelling gives wallet money back without this permission."""
        got = lambda user: [(r.branch, r.source, r.can_refund, r.can_cancel, r.undecided) for r in self.rows(user)]  # noqa: E731
        a, b = self.a.name, self.b.name
        self.assertEqual(got(self.manager), [(a, "cancel_only", False, True, False)])
        self.assertEqual(self.rows(self.manager)[0].role, "manager")
        self.assertEqual({x[0] for x in got(self.boss)}, {a, b})
        self.assertEqual(got(self.waiter), [])
        extra = {"created_by": self.owner, "permission": Permission.objects.get(slug="orders.cancel")}
        row = PermissionOverride.objects.create(membership=self.member(self.waiter), effect="allow", **extra)
        self.assertEqual(got(self.waiter), [(a, "cancel_only", False, True, False)])
        row.delete()
        PermissionOverride.objects.create(membership=self.member(self.manager), effect="deny", **extra)
        self.assertEqual(got(self.manager), [(a, "cancel_only", False, False, False)])
        # Refunds refused, cancelling not: both are said.
        self.done(self.extra(self.owner, REFUND, self.role.membership, "deny"))
        self.assertEqual({(r.source, r.can_refund, r.can_cancel) for r in self.rows(self.cashier)},
                         {("refused", False, None), ("cancel_only", False, True)})
        # Whoever can cancel according to the application is in the list, and nobody else.
        from access.authorization.console_workspace import user_has_console_permissions

        listed = {(r.membership_id, r.branch_id) for r in refund_access.people(self.tenant.pk) if r.membership_id and r.can_cancel}
        real = {(str(m.pk), str(br.pk)) for m in StaffMembership.objects.filter(tenant=self.tenant) for br in (self.a, self.b)
                if user_has_console_permissions(user=m.user, tenant_id=self.tenant.pk, branch_id=br.pk, permission_slugs=("orders.cancel",))}
        self.assertEqual(listed, real)
        self.assertIn("can cancel orders but not give refunds", self.out("--tenant", str(self.tenant.pk)))

    def test_it_waits_for_the_decision(self):
        self.as_before(self.waiter)
        with self.assertRaisesMessage(RuntimeError, "2 people"):
            self.forward()
        self.assertTrue(RolePermission.objects.filter(role__slug="cashier", permission=self.refund).exists())
        for bad in ([], ["--by", self.manager.email], ["--by", "nobody@example.com"]):
            with self.assertRaises(CommandError):
                self.out("--rest", "refuse", *bad)
        self.assertFalse(PermissionOverride.objects.filter(effect="deny").exists())

    def test_keeping_and_refusing(self):
        self.as_before(self.waiter)
        both, both_role = self.staff("cashier", self.a, self.b)
        other, other_role = self.staff("cashier", self.a)
        with self.assertRaisesMessage(CommandError, "can also refund at"):  # one branch is not forgotten in silence
            self.out("--allow", self.key(both_role, self.a), "--by", self.owner.email)
        with self.assertRaisesMessage(CommandError, "needs the branch"):
            self.out("--allow", self.key(self.role), "--by", self.owner.email)
        self.assertFalse(BranchPermission.objects.exists())
        self.out("--allow", self.key(self.role, self.a), self.key(both_role, self.a), self.key(self.waiters_role, self.a),
                 "--refuse", self.key(both_role, self.b), self.key(other_role), "--by", self.owner.email)
        self.assertEqual(second.open_places(apps), {})
        self.forward()
        self.assertEqual([self.can(u) for u in (self.cashier, both, other, self.waiter)],
                         [(True, False), (True, False), (False, False), (True, False)])
        self.assertFalse(PermissionOverride.objects.filter(permission=self.refund, effect="allow").exists())
        self.assertFalse(RolePermission.objects.filter(role__slug="cashier", permission=self.refund).exists())
        self.assertEqual(PermissionAudit.objects.filter(action="override.removed").count(), 1)
        self.assertEqual(PermissionAudit.objects.filter(metadata__reason="not kept at this branch").count(), 1)

    def test_admins_wait_for_a_decision_too(self):
        self.as_before(roles=("cashier", "admin"))
        at_a, role_a = self.staff("admin", self.a)
        # The owner and a superuser lose nothing, also when they are staff there.
        for user in (self.owner, self.root):
            member, _ = StaffMembership.objects.get_or_create(user=user, tenant=self.tenant, defaults={"status": "active"})
            create_canonical_assignment(membership=member, role=get_role("admin"), branch_ids=[self.a.pk])
        self.assertEqual(second.open_places(apps), {
            self.role.membership_id: {self.a.pk}, role_a.membership_id: {self.a.pk}, self.member(self.admin).pk: None})
        self.assertEqual({(r.branch, r.source, r.can_refund, r.undecided) for r in self.rows(self.admin)},
                         {(b.name, "role", True, True) for b in (self.a, self.b)})
        self.out("--allow", self.key(role_a, self.a), "--by", self.owner.email)
        with self.assertRaisesMessage(RuntimeError, "2 people"):
            self.forward()
        self.out("--rest", "refuse", "--by", self.owner.email)
        self.forward()
        self.assertEqual([self.can(u) for u in (at_a, self.admin, self.cashier, self.owner)],
                         [(True, False), (False, False), (False, False), (True, True)])
        self.assertEqual(set(RolePermission.objects.filter(permission=self.refund).values_list("role__slug", flat=True)), {"owner"})

    def test_going_back_gives_nothing_back(self):
        """Before and after anybody was given anything."""
        for _ in range(2):
            with self.assertNoLogs(level="ERROR"):
                import contextlib

                said = StringIO()
                with contextlib.redirect_stdout(said):
                    second.stay_out(apps, None)
            self.assertIn("WARNING", said.getvalue())
            self.assertFalse(RolePermission.objects.filter(role__slug="cashier", permission=self.refund).exists())
            self.assertEqual(self.can(self.cashier)[0], BranchPermission.objects.exists())
            self.put(self.owner, self.role.membership, self.a)

    def test_the_table_is_not_dropped_once_used(self):
        first.only_if_never_used(apps, None)
        self.done(self.put(self.owner, self.role.membership, self.a), 200)
        with self.assertRaises(RuntimeError):
            first.only_if_never_used(apps, None)
        self.done(self.put(self.owner, self.role.membership, self.a, allowed=False), 200)
        with self.assertRaises(RuntimeError):  # the history counts too
            first.only_if_never_used(apps, None)
