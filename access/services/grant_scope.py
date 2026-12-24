"""Who may give, change or take away which role and permission, and where.

One rule for every way in (staff list, invitation, extra permissions, admin
site). A person can pass on only what they have themselves, only where they have
it, and never to themselves:

* the business's owner and a platform superuser are not limited;
* anyone else needs ``staff.manage`` at every branch the grant reaches, through
  an assignment that is in force now and is not read-only;
* every permission of the role must be theirs at each of those branches, or be
  in ``MAY_ALSO_GIVE``;
* "all branches" (also future ones) only from someone who has all branches;
* a grant that reaches somewhere else (a central store) is judged by the app
  that owns that place, see ``register_reach``;
* changing or removing a grant needs the same rights as making it, so nobody
  can take a role away from a person above them.
"""
from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Q
from django.utils import timezone

from access.authorization.platform import is_platform_superuser
from access.authorization.tenant_access import TenantOwnerChecker
from access.constants import MembershipStatus
from access.models import (
    AssignmentMode, AssignmentStatus, PermissionOverride, Role, RolePermission, StaffAssignment, StaffMembership,
)
from accounts.models import User
from core.exceptions import GrantNotAllowedException

STAFF_MANAGE = "staff.manage"

# A branch manager hires cashiers, waiters and marketing people although these
# roles hold a few permissions the manager role does not. Exactly these are
# allowed; a permission added to one of the roles later is refused until it is
# added here on purpose.
MAY_ALSO_GIVE = {
    "manager": {
        "cashier": frozenset({"payments.refund"}),
        "waiter": frozenset({"notifications.preferences"}),
        "marketing": frozenset({
            "analytics.export", "analytics.view", "loyalty.manage", "loyalty.view",
            "promotions.manage", "promotions.view",
        }),
    },
}

# ``check(actor, assignment_ids, permissions) -> bool``: may this person decide
# about these permissions at the other places these assignments reach?
_reach_checks: list = []


def register_reach(check) -> None:
    if check not in _reach_checks:
        _reach_checks.append(check)


@dataclass(frozen=True)
class _Held:
    role_id: object
    role_slug: str
    everywhere: bool
    branches: frozenset


def role_permissions(role_id) -> set[str]:
    return set(RolePermission.objects.filter(role_id=role_id).values_list("permission__slug", flat=True))


class GrantScope:
    """What one person may hand out in one business."""

    def __init__(self, *, actor, tenant_id):
        self.actor = actor
        self.unlimited = is_platform_superuser(actor) or (
            actor.is_active and TenantOwnerChecker().is_owner(user=actor, tenant_id=tenant_id))
        self._held: list[_Held] = []
        self._role_permissions: dict = {}
        self._allow: set[str] = set()
        self._deny: set[str] = set()
        if self.unlimited or not actor.is_active:
            return
        membership = StaffMembership.objects.filter(
            user_id=actor.pk, tenant_id=tenant_id, status=MembershipStatus.ACTIVE).first()
        if membership is None:
            return
        now = timezone.now()
        rows = StaffAssignment.objects.filter(
            Q(valid_from=None) | Q(valid_from__lte=now), Q(valid_until=None) | Q(valid_until__gt=now),
            membership=membership, status=AssignmentStatus.ACTIVE, mode=AssignmentMode.MANAGE,
        ).select_related("role").prefetch_related("locations")
        for a in rows:
            self._held.append(_Held(a.role_id, a.role.slug, a.all_locations,
                                    frozenset(x.branch_id for x in a.locations.all())))
            self._role_permissions[a.role_id] = role_permissions(a.role_id)
        for slug, effect in PermissionOverride.objects.filter(membership=membership).values_list("permission__slug", "effect"):
            (self._allow if effect == "allow" else self._deny).add(slug)

    def _here(self, branch_id) -> list[_Held]:
        """Assignments that reach this branch; ``None`` = all branches."""
        return [h for h in self._held if h.everywhere or (branch_id is not None and branch_id in h.branches)]

    def _permissions(self, held) -> set[str]:
        if not held:
            return set()  # an extra permission opens no branch by itself
        slugs = set().union(*(self._role_permissions[h.role_id] for h in held))
        return (slugs | self._allow) - self._deny

    def covers(self, permissions: set[str], branches, *, role_slug: str | None = None) -> bool:
        """``branches``: ids, or ``None`` for all branches."""
        if self.unlimited:
            return True
        for branch_id in ([None] if branches is None else branches):
            held = self._here(branch_id)
            mine = self._permissions(held)
            if STAFF_MANAGE not in mine:
                return False
            also = set().union(*(MAY_ALSO_GIVE.get(h.role_slug, {}).get(role_slug, ()) for h in held)) - self._deny
            if permissions - mine - also:
                return False
        return branches is None or bool(branches)


def _refuse(why: str):
    raise GrantNotAllowedException(detail=why)


def _actor(actor_id) -> User:
    actor = User.objects.filter(pk=actor_id).first()
    if actor is None:
        _refuse("Unknown person.")
    return actor


def lock_people(*, tenant_id, membership_id, actor_id) -> None:
    """Hold both memberships until the grant is saved: if the giver is losing
    their own role at this moment, one of the two waits for the other."""
    list(StaffMembership.objects.select_for_update(no_key=True).filter(tenant_id=tenant_id)
         .filter(Q(pk=membership_id) | Q(user_id=actor_id)).order_by("pk").values_list("pk", flat=True))


def _reach(assignment) -> list | None:
    return None if assignment.all_locations else [x.branch_id for x in assignment.locations.all()]


def _elsewhere(actor, assignment_ids, permissions) -> bool:
    return all(check(actor, assignment_ids, permissions) for check in _reach_checks)


def _may_decide_about(scope: GrantScope, assignment) -> bool:
    """This grant is not above the person's own rights."""
    if scope.unlimited:
        return True
    permissions = role_permissions(assignment.role_id)
    return (scope.covers(permissions, _reach(assignment), role_slug=assignment.role.slug)
            and _elsewhere(scope.actor, [assignment.pk], permissions))


def check_role_grant(*, actor_id, membership, role: Role, branches, assignment=None) -> None:
    """Giving ``role`` at ``branches`` (None = all), or changing ``assignment`` to it."""
    actor = _actor(actor_id)
    scope = GrantScope(actor=actor, tenant_id=membership.tenant_id)
    if scope.unlimited:
        return
    if membership.user_id == actor.pk:
        _refuse("You cannot change your own roles.")
    if assignment is not None and not _may_decide_about(scope, assignment):
        _refuse("This role was given above your own access.")
    permissions = role_permissions(role.pk)
    if not scope.covers(permissions, branches, role_slug=role.slug) or (
            assignment is not None and not _elsewhere(actor, [assignment.pk], permissions)):
        _refuse("You can only give a role within your own access and branches.")


def check_role_revoke(*, actor_id, assignment) -> None:
    actor = _actor(actor_id)
    if assignment.membership.user_id == actor.pk:
        return  # giving a role up makes nobody stronger
    if not _may_decide_about(GrantScope(actor=actor, tenant_id=assignment.membership.tenant_id), assignment):
        _refuse("This role was given above your own access.")


def check_member(*, actor_id, membership) -> None:
    """Suspending, reactivating or removing someone touches all of their roles."""
    actor = _actor(actor_id)
    if membership.user_id == actor.pk:
        return
    scope = GrantScope(actor=actor, tenant_id=membership.tenant_id)
    if scope.unlimited:
        return
    rows = _current(membership)
    if not all(_may_decide_about(scope, a) for a in rows):
        _refuse("This person has roles above your own access.")
    if not rows and PermissionOverride.objects.filter(membership=membership).exists() and not scope.covers(set(), None):
        _refuse("This person has permissions above your own access.")


def _current(membership) -> list[StaffAssignment]:
    return list(StaffAssignment.objects.filter(membership=membership).exclude(status=AssignmentStatus.REVOKED)
                .select_related("role").prefetch_related("locations"))


def check_override(*, actor_id, membership, permission_slug: str, gives: bool) -> None:
    """An extra permission applies wherever the person works, so the giver needs
    it at all of those places. ``gives``: the person may end up with more than
    before (allowing something, or lifting a refusal)."""
    actor = _actor(actor_id)
    scope = GrantScope(actor=actor, tenant_id=membership.tenant_id)
    if is_platform_superuser(actor):
        return
    if membership.user_id == actor.pk:
        _refuse("You cannot change your own permissions.")
    if scope.unlimited:
        return
    check_member(actor_id=actor_id, membership=membership)
    rows = _current(membership)
    if not rows:  # no branch yet: it would count wherever they work later
        places = None
    elif any(a.all_locations for a in rows):
        places = None
    else:
        places = {b for a in rows for b in _reach(a)}
    needed = {permission_slug} if gives else set()
    if not scope.covers(needed, places) or not _elsewhere(actor, [a.pk for a in rows], needed):
        _refuse("You can only give permissions you hold yourself, at every branch this person works at.")
