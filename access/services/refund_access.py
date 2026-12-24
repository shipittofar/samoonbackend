"""Who can give refunds, at which branch, where that comes from and why; and who
else can cancel orders: before migration 0024 a cancelled order that was paid from
the wallet gives the money back without asking for ``payments.refund``. Reads only."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module

from django.apps import apps
from django.utils import timezone

from access.models import (
    AssignmentStatus, BranchPermission, PermissionOverride, RolePermission, StaffAssignment, StaffMembership,
)
from access.services import branch_permission_bll, grant_scope
from accounts.models import User
from tenants.models import Branch, Tenant
from tenants.models.tenant import OwnerStatus

REFUND = "payments.refund"
CANCEL = "orders.cancel"
# The question the migration asks, so that both always agree.
open_places = import_module("access.migrations.0024_refund_by_name").open_places


@dataclass
class Row:
    """One person at one branch (owners and superusers: all branches at once)."""
    business: str
    person: str
    branch: str
    can_refund: bool
    # superuser, owner, role, by_name, by_name_everywhere (from before), refused,
    # cancel_only (no refunds of their own, see the top)
    source: str
    given_by: str
    reason: str
    # Somebody other than the owner or a superuser gave it, or nobody knows who did.
    indirect: bool = False
    # Will be lost at this branch unless somebody decides (migration 0024).
    undecided: bool = False
    membership_id: str | None = None
    branch_id: str | None = None
    can_cancel: bool | None = None  # None: see the person's other lines
    role: str = ""
    role_status: str = ""  # its status, or what its dates make of it
    member_status: str = ""
    given_on: str = ""  # the permission, or the role that brings it
    ends_on: str = ""


def _name(user) -> str:
    return " ".join(x for x in (user.first_name, user.last_name) if x) or f"user {str(user.pk)[:8]}"


def _by(user, tenant_id) -> tuple[str, bool]:
    """Who gave it, and whether that was the owner or a superuser."""
    if user is None:
        return "unknown", False
    if user.is_superuser:
        return "superuser", True
    if grant_scope.is_at_the_top(user.pk, tenant_id):
        return "owner", True
    return f"staff: {_name(user)}", False


def _dates(row) -> str:
    now = timezone.now()
    if row.valid_until and row.valid_until <= now:
        return f", ENDED {row.valid_until:%Y-%m-%d} but still counts"
    if row.valid_from and row.valid_from > now:
        return f", starts {row.valid_from:%Y-%m-%d} but already counts"
    return f", until {row.valid_until:%Y-%m-%d}" if row.valid_until else ""


def _day(value) -> str:
    return f"{value:%Y-%m-%d}" if value else ""


def _role_status(row) -> str:
    now = timezone.now()
    if row.status != AssignmentStatus.ACTIVE:
        return row.status
    if row.valid_until and row.valid_until <= now:
        return "ended by date"
    return "not started" if row.valid_from and row.valid_from > now else "active"


def _roles_with(slug) -> set:
    return set(RolePermission.objects.filter(permission__slug=slug).values_list("role_id", flat=True))


def people(tenant_id=None) -> list[Row]:
    result = [Row("every business", _name(u), "all branches", True, "superuser", "-", "platform superuser", can_cancel=True)
              for u in User.objects.filter(is_superuser=True, is_active=True)] if tenant_id is None else []
    holding, cancelling = _roles_with(REFUND), _roles_with(CANCEL)
    waiting = open_places(apps)
    tenants = Tenant.objects.select_related("owner__user").order_by("name")
    for tenant in tenants.filter(pk=tenant_id) if tenant_id else tenants:
        if tenant.owner_id:
            able = tenant.owner.status != OwnerStatus.SUSPENDED
            result.append(Row(tenant.name, _name(tenant.owner.user), "all branches", able, "owner", "-", "owns the business",
                              can_cancel=able, member_status=f"owner {tenant.owner.status or 'active'}"))
        branches = list(Branch.objects.filter(tenant=tenant).order_by("name"))
        members = StaffMembership.objects.filter(tenant=tenant).exclude(status="removed")
        for m in members.select_related("user").order_by("created_at"):
            result += _member(tenant, m, branches, holding, cancelling, waiting)
    return result


def _where(row) -> str:
    return f"role {row.role.slug} {'at all branches' if row.all_locations else 'at this branch'}{_dates(row)}"


def _member(tenant, m, branches, holding, cancelling, waiting) -> list[Row]:
    from access.authorization.console_workspace import user_has_console_permissions
    from orders.services.payments import may_refund

    rows = list(StaffAssignment.objects.filter(membership=m).exclude(status=AssignmentStatus.REVOKED)
                .select_related("role", "granted_by").prefetch_related("locations"))
    extra = {o.permission.slug: o for o in PermissionOverride.objects.filter(
        membership=m, permission__slug__in=(REFUND, CANCEL)).select_related("created_by", "permission")}
    old, cancel = extra.get(REFUND), extra.get(CANCEL)
    cancel_extra = cancel if cancel is not None and cancel.effect == "allow" else None
    named = {g.branch_id: g for g in BranchPermission.objects.filter(
        membership=m, permission__slug=REFUND).select_related("created_by")}
    if not named and old is None and cancel_extra is None and not any(a.role_id in holding | cancelling for a in rows):
        return []
    undecided = waiting.get(m.pk, set())
    result = []

    def may_cancel(branch) -> bool:
        if branch is None:  # no role yet: an extra permission counts wherever they start
            return m.status == "active" and cancel_extra is not None
        return user_has_console_permissions(
            user=m.user, tenant_id=tenant.pk, branch_id=branch.pk, permission_slugs=(CANCEL,))

    def add(branch, source, by, reason, before=False, role=None, given_on=None):
        """``before``: from a role or an extra permission without a branch. It no
        longer counts in this version, but does in the one that is running
        until migration 0024."""
        who, top = _by(by, tenant.pk)
        can = bool(branch) and (m.status == "active" and not refused if before else may_refund(m.user, branch))
        if m.status != "active":
            reason += f"; not now: membership is {m.status}"
        elif refused and not can:
            reason += f"; refunds refused by {_by(old.created_by, tenant.pk)[0]}"
        result.append(Row(
            tenant.name, _name(m.user), branch.name if branch else "no branch", can, source, who, reason, not top,
            m.pk in waiting and (undecided is None or branch is None or branch.pk in undecided),
            str(m.pk), str(branch.pk) if branch else None, may_cancel(branch),
            role=role.role.slug if role else "", role_status=_role_status(role) if role else "", member_status=m.status,
            given_on=_day(given_on or (role and (role.granted_at or role.created_at))), ends_on=_day(role and role.valid_until)))

    def add_cancel(branch, by, reason, **more):
        add(branch, "cancel_only", by, reason, **more)
        row = result[-1]
        row.can_refund = row.undecided = False
        if m.status == "active" and not row.can_cancel:
            row.reason += "; not now: cancelling is refused or the role does not count"

    refused = old is not None and old.effect == "deny"
    for branch in branches:
        here = [a for a in rows if a.all_locations or any(x.branch_id == branch.pk for x in a.locations.all())]
        lines = len(result)
        for a in here:
            if a.role_id in holding:
                add(branch, "role", a.granted_by, _where(a), before=a.status == AssignmentStatus.ACTIVE, role=a)
        if old is not None and not refused and here:
            add(branch, "by_name_everywhere", old.created_by, "extra permission without a branch, works here", before=True,
                given_on=old.created_at)
        if branch.pk in named:
            works = branch_permission_bll.works_at(m.pk, branch.pk)
            add(branch, "by_name", named[branch.pk].created_by,
                "given by name for this branch" + ("" if works else "; not now: no role in force here"),
                role=here[0] if len(here) == 1 else None, given_on=named[branch.pk].created_at)
        if len(result) == lines:  # nothing about refunds here
            for a in here:
                if a.role_id in cancelling:
                    add_cancel(branch, a.granted_by, f"can cancel orders: {_where(a)}", role=a)
            if cancel_extra is not None and here:
                add_cancel(branch, cancel_extra.created_by, "can cancel orders: extra permission, works here",
                           given_on=cancel_extra.created_at)
    if old is not None and not refused and not rows:
        add(None, "by_name_everywhere", old.created_by, "extra permission without a branch; has no role",
            given_on=old.created_at)
    elif cancel_extra is not None and not rows:
        add_cancel(None, cancel_extra.created_by, "can cancel orders: extra permission; has no role", given_on=cancel_extra.created_at)
    if refused and all(r.source == "cancel_only" for r in result):
        who, _ = _by(old.created_by, tenant.pk)
        result.append(Row(tenant.name, _name(m.user), "all branches", False, "refused", who, "refused by name",
                          membership_id=str(m.pk), member_status=m.status, given_on=_day(old.updated_at)))
    return result
