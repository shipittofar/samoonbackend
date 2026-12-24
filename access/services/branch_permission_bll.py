"""Extra permissions that count at one branch only (``BY_BRANCH``).

``payments.refund`` is given to a person at a branch by the owner or a superuser,
never through a role or as an ordinary extra permission. It counts only while a role of theirs is in force at that branch,
and is taken away, for good, when they stop working there: coming back, or going
to another branch, needs a new decision."""
from __future__ import annotations

from django.db import transaction
from rest_framework.exceptions import ValidationError

from access.models import BranchPermission, Permission, PermissionOverride, StaffAssignment, StaffMembership
from access.services import grant_scope
from access.services.assignment_scope import filter_assignments_covering_branch, filter_assignments_in_force
from access.services.permission_audit_bll import permission_audit_bll
from core.exceptions import BranchNotFoundException, GrantNotAllowedException, StaffMembershipNotFoundException
from tenants.models import Branch

BY_BRANCH = grant_scope.BY_BRANCH


def works_at(membership_id, branch_id) -> bool:
    """A role of theirs is in force there now (dates included)."""
    rows = filter_assignments_in_force(StaffAssignment.objects.filter(membership_id=membership_id))
    return filter_assignments_covering_branch(rows, branch_id=branch_id).exists()


def at(membership, branch_id) -> list[BranchPermission]:
    rows = list(BranchPermission.objects.filter(membership=membership, branch_id=branch_id).select_related("permission"))
    return rows if rows and works_at(membership.pk, branch_id) else []


def _place(tenant_id, membership_id, branch_id):
    membership = StaffMembership.objects.filter(pk=membership_id, tenant_id=tenant_id).first()
    if membership is None:
        raise StaffMembershipNotFoundException()
    branch = Branch.objects.filter(pk=branch_id, tenant_id=tenant_id).first()
    if branch is None:
        raise BranchNotFoundException()
    return membership, branch


@transaction.atomic
def give(*, tenant_id, membership_id, branch_id, slug: str, actor_id) -> BranchPermission:
    membership, branch = _place(tenant_id, membership_id, branch_id)
    if slug not in BY_BRANCH:
        raise ValidationError({"permission": "This permission is not given per branch."})
    grant_scope.lock_people(tenant_id=tenant_id, membership_id=membership.pk, actor_id=actor_id)
    membership.refresh_from_db()
    grant_scope.check_branch_permission(actor_id=actor_id, membership=membership)
    if membership.status != "active" or not works_at(membership.pk, branch.pk):
        raise ValidationError({"branch_id": "This person does not work at this branch now."})
    if PermissionOverride.objects.filter(membership=membership, permission__slug=slug, effect="deny").exists():
        raise ValidationError({"permission": "This permission is refused for this person. Remove the refusal first."})
    row, new = BranchPermission.objects.get_or_create(
        membership=membership, branch=branch, permission=Permission.objects.get(slug=slug),
        defaults={"created_by_id": actor_id})
    if new:
        permission_audit_bll.record_branch_permission(row=row, actor_id=actor_id, given=True)
    return row


@transaction.atomic
def take(*, tenant_id, membership_id, branch_id, slug: str, actor_id) -> None:
    membership, branch = _place(tenant_id, membership_id, branch_id)
    grant_scope.lock_people(tenant_id=tenant_id, membership_id=membership.pk, actor_id=actor_id)
    grant_scope.check_branch_permission(actor_id=actor_id, membership=membership)
    for row in BranchPermission.objects.filter(membership=membership, branch=branch, permission__slug=slug):
        _end(row, actor_id, "taken away")


def _end(row, actor_id, why: str) -> None:
    permission_audit_bll.record_branch_permission(row=row, actor_id=actor_id, given=False, why=why)
    row.delete()


def end_where_not_working(membership, actor_id=None) -> None:
    """Call inside the transaction, before and after a change of roles: before,
    so that prolonging a role that has ended does not bring these back."""
    for row in BranchPermission.objects.filter(membership=membership).select_related("permission", "membership"):
        if not works_at(membership.pk, row.branch_id):
            _end(row, actor_id, "no longer works at this branch")


def overview(*, tenant_id, membership_id, viewer) -> list[dict]:
    membership = StaffMembership.objects.filter(pk=membership_id, tenant_id=tenant_id).first()
    if membership is None:
        raise StaffMembershipNotFoundException()
    given = {(g.branch_id, g.permission.slug): g for g in BranchPermission.objects.filter(
        membership=membership).select_related("permission", "created_by")}
    refused = set(PermissionOverride.objects.filter(
        membership=membership, effect="deny", permission__slug__in=BY_BRANCH).values_list("permission__slug", flat=True))
    can_change = _may_decide(viewer, membership)
    result = []
    for branch in Branch.objects.filter(tenant_id=tenant_id).order_by("name"):
        if not works_at(membership.pk, branch.pk):
            continue
        for slug in sorted(BY_BRANCH):
            row = given.get((branch.pk, slug))
            result.append({
                "permission": slug, "branch_id": str(branch.pk), "branch_name": branch.name,
                "allowed": row is not None and slug not in refused, "refused": slug in refused,
                "given_by_name": " ".join(x for x in (row.created_by.first_name, row.created_by.last_name) if x) if row else None,
                "given_at": row.created_at if row else None,
                "can_change": can_change,
            })
    return result


def _may_decide(viewer, membership) -> bool:
    try:
        grant_scope.check_branch_permission(actor_id=viewer.pk, membership=membership)
    except GrantNotAllowedException:
        return False
    return True
