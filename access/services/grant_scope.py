"""Who may give, change or take away which role and permission, and where.

One rule for every way in (staff list, invitation, extra permissions, admin
site). What counts is not only what a person *has* but where it *came from*:

* the business's owner and a platform superuser are not limited;
* anyone else passes on only what belongs to the role that makes them a manager
  of staff (the role that holds ``staff.manage``), only at the branches of that
  role, never to themselves. What they got besides it (a second role, an extra
  permission) is for their own use: it cannot be passed on. ``staff.manage`` as
  an extra permission makes somebody a manager of staff only when the owner or
  a superuser gave it;
* ``BY_BRANCH`` permissions (refunds) have nothing to do with roles: only the
  owner or a superuser gives, takes away or refuses them, to one person at one
  branch (``branch_permission_bll``). No role, admin included, passes them on,
  also not somebody who holds one;
* people cannot add their rights together. A person who manages staff, or would
  by this change, gets something only from someone who could have given them
  everything they have;
* a role at a new branch also carries the person's extra permissions there, so
  the giver must be able to give those too;
* a refusal or a suspension is lifted by the one who made it, or by the owner;
* "all branches" (also future ones) only from someone who has all branches;
* a grant that reaches somewhere else (a central store) is judged by the app
  that owns that place, see ``register_reach``;
* changing or removing a grant needs the same rights as making it, so nobody
  can take a role away from a person above them.

So however many managers work together, in whatever order or circle, none of
them ends with more than one of them could have given to a newcomer.
"""
from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Q
from django.utils import timezone

from access.authorization.platform import is_platform_superuser
from access.authorization.tenant_access import TenantOwnerChecker
from access.constants import MembershipStatus
from access.models import (
    AssignmentMode, AssignmentStatus, BranchPermission, PermissionAudit, PermissionAuditAction, PermissionOverride, Role, RolePermission,
    StaffAssignment, StaffMembership,
)
from accounts.models import User
from core.exceptions import GrantNotAllowedException

STAFF_MANAGE = "staff.manage"

# Money going out is the owner's decision, person by person and branch by branch.
BY_BRANCH = frozenset({"payments.refund"})
# Only about the person's own settings: giving it gives no power.
OWN_SETTINGS = frozenset({"notifications.preferences"})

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


def _at_the_top(user, tenant_id) -> bool:
    return is_platform_superuser(user) or (
        user.is_active and TenantOwnerChecker().is_owner(user=user, tenant_id=tenant_id))


class GrantScope:
    """What one person may hand out in one business."""

    def __init__(self, *, actor, tenant_id):
        self.actor = actor
        self.unlimited = _at_the_top(actor, tenant_id)
        self._held: list[_Held] = []
        self._role_permissions: dict = {}
        self._deny: set[str] = set()
        self._made_manager = False  # staff.manage as an extra permission, from the top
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
        for row in PermissionOverride.objects.filter(membership=membership).select_related("permission", "created_by"):
            if row.effect == "deny":
                self._deny.add(row.permission.slug)
            elif row.permission.slug == STAFF_MANAGE:
                self._made_manager = _at_the_top(row.created_by, tenant_id)

    def _managing(self, branch_id=None, *, anywhere=False) -> list[_Held]:
        """The roles that make this person a manager of staff at this branch
        (``None`` = all branches)."""
        if STAFF_MANAGE in self._deny:
            return []
        return [h for h in self._held
                if (anywhere or h.everywhere or (branch_id is not None and branch_id in h.branches))
                and (self._made_manager or STAFF_MANAGE in self._role_permissions[h.role_id])]

    def _may_pass_on(self, held) -> set[str]:
        slugs = set(OWN_SETTINGS)
        for h in held:
            slugs |= self._role_permissions[h.role_id]
        return slugs - self._deny - BY_BRANCH

    def covers(self, permissions: set[str], branches) -> bool:
        """``branches``: ids, or ``None`` for all branches."""
        if self.unlimited:
            return True
        for branch_id in ([None] if branches is None else branches):
            held = self._managing(branch_id)
            if not held or permissions - self._may_pass_on(held):
                return False
        return branches is None or bool(branches)

    def standing(self) -> str:
        """In what capacity they act, for the audit."""
        if self.unlimited:
            return "superuser" if is_platform_superuser(self.actor) else "owner"
        return ",".join(sorted({h.role_slug for h in self._managing(anywhere=True)})) or "none"


def _refuse(why: str):
    raise GrantNotAllowedException(detail=why)


def _actor(actor_id) -> User:
    actor = User.objects.filter(pk=actor_id).first()
    if actor is None:
        _refuse("Unknown person.")
    return actor


def is_at_the_top(actor_id, tenant_id) -> bool:
    """The owner of this business, or a platform superuser."""
    return _at_the_top(_actor(actor_id), tenant_id)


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
    return (scope.covers(permissions, _reach(assignment))
            and _elsewhere(scope.actor, [assignment.pk], permissions))


def _places(rows) -> set | None:
    """Every branch these roles reach; ``None`` = all."""
    if any(a.all_locations for a in rows):
        return None
    return {b for a in rows for b in _reach(a)}


def _extras(membership) -> set[str]:
    return set(PermissionOverride.objects.filter(membership=membership, effect="allow")
               .values_list("permission__slug", flat=True))


def _named(membership) -> set[str]:
    """What they have besides their roles, wherever it counts."""
    return _extras(membership) | set(
        BranchPermission.objects.filter(membership=membership).values_list("permission__slug", flat=True))


def _manages_staff(rows, extras) -> bool:
    return STAFF_MANAGE in extras or any(STAFF_MANAGE in role_permissions(a.role_id) for a in rows)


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
    if not scope.covers(permissions, branches) or (
            assignment is not None and not _elsewhere(actor, [assignment.pk], permissions)):
        _refuse("You can only give a role within your own access and branches.")

    rows, extras = _current(membership), _extras(membership)
    others = [a for a in rows if assignment is None or a.pk != assignment.pk]
    rest = _places(others)
    after = None if branches is None or rest is None else rest | set(branches)
    if STAFF_MANAGE in permissions or _manages_staff(others, extras):
        # Otherwise two managers could put their branches or rights together.
        extras = _named(membership)
        if not all(_may_decide_about(scope, a) for a in others) or (extras and not scope.covers(extras, after)):
            _refuse("This person manages staff and also has access beyond yours. Only the owner can add to it.")
    elif extras:
        # Extra permissions count wherever the person works. Never had a role: they count everywhere already.
        before = _places(rows) if StaffAssignment.objects.filter(membership=membership).exists() else None
        new = set() if before is None else None if after is None else after - before
        if (new is None or new) and not scope.covers(extras, new):
            _refuse("This person has extra permissions you cannot give at this branch. Only the owner can.")


def check_role_revoke(*, actor_id, assignment) -> None:
    actor = _actor(actor_id)
    if assignment.membership.user_id == actor.pk:
        return  # giving a role up makes nobody stronger
    if not _may_decide_about(GrantScope(actor=actor, tenant_id=assignment.membership.tenant_id), assignment):
        _refuse("This role was given above your own access.")


def _suspended_by(membership):
    return (PermissionAudit.objects.filter(
        membership=membership, action=PermissionAuditAction.MEMBERSHIP_STATUS_CHANGED,
        metadata__new_value__status=MembershipStatus.SUSPENDED).order_by("-created_at")
        .values_list("actor_id", flat=True).first())


def check_member(*, actor_id, membership, activates: bool = False) -> None:
    """Suspending, reactivating or removing someone touches all of their roles.
    ``activates``: gives them back everything they had, extra permissions too."""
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
    # Removing and inviting again would undo a suspension just as well.
    if membership.status == MembershipStatus.SUSPENDED and _suspended_by(membership) != actor.pk:
        _refuse("Only the person who suspended this member, or the owner, can change this.")
    if activates:
        extras = _named(membership)
        if extras and not scope.covers(extras, _places(rows) if rows else None):
            _refuse("This person has permissions above your own access.")


def _current(membership) -> list[StaffAssignment]:
    return list(StaffAssignment.objects.filter(membership=membership).exclude(status=AssignmentStatus.REVOKED)
                .select_related("role").prefetch_related("locations"))


def check_override(*, actor_id, membership, permission_slug: str, gives: bool, override=None) -> None:
    """An extra permission applies wherever the person works, so the giver needs
    it at all of those places. ``gives``: the person may end up with more than
    before (allowing something, or lifting a refusal). ``override``: the row as
    it is now, when it is being changed."""
    actor = _actor(actor_id)
    scope = GrantScope(actor=actor, tenant_id=membership.tenant_id)
    if is_platform_superuser(actor):
        return
    if membership.user_id == actor.pk:
        _refuse("You cannot change your own permissions.")
    if scope.unlimited:
        return
    if permission_slug in BY_BRANCH:
        _refuse("Only the owner decides about this permission.")
    if override is not None and override.effect == "deny" and override.created_by_id != actor.pk:
        _refuse("Only the person who refused this permission, or the owner, can change it.")
    check_member(actor_id=actor_id, membership=membership)
    rows, extras = _current(membership), _extras(membership)
    places = _places(rows) if rows else None  # no branch yet: it would count wherever they work later
    needed = {permission_slug} if gives else set()
    if gives and _manages_staff(rows, extras | needed):
        needed |= _named(membership)  # see check_role_grant
    if not scope.covers(needed, places) or not _elsewhere(actor, [a.pk for a in rows], needed):
        _refuse("You can only give permissions you hold yourself, at every branch this person works at.")


def check_branch_permission(*, actor_id, membership) -> None:
    """Giving or taking away a ``BY_BRANCH`` permission: the owner in their own
    business (the caller finds person and branch inside it), a superuser in any,
    nobody else, whatever their role."""
    actor = _actor(actor_id)
    if not _at_the_top(actor, membership.tenant_id):
        _refuse("Only the owner decides about this permission.")
    if membership.user_id == actor.pk:
        _refuse("You cannot change your own permissions.")
