"""Asking for approval, deciding, and using an approval once."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils import timezone

from bizcore.errors import (
    ApprovalClosedException, ApprovalNotFoundException, ApprovalRequiredException, InvalidPolicyException,
    ReasonRequiredException, SelfApprovalException,
)
from bizcore.models import (
    ApprovalDecision, ApprovalMode, ApprovalPolicy, ApprovalRequest, ApprovalStatus,
)
from bizcore.services import audit, modules
from bizcore.services.authorization import allowed, hold_people, is_owner, require_owner
from core.exceptions import PermissionDeniedException

VALID_FOR = timedelta(days=7)
DECIDE = "approvals.decide"
MAX_VALUE = Decimal("9999999999999999.9999")


@dataclass(frozen=True)
class Rule:
    mode: str
    required_count: int


# Nobody decided: ask first.
STRICT = Rule(ApprovalMode.BEFORE, 1)


def rule_for(*, tenant_id, site_id, action: str, value: Decimal | None) -> Rule:
    rows = list(ApprovalPolicy.objects.filter(tenant_id=tenant_id, action=action, site_id=site_id).order_by("min_value"))
    if not rows and site_id is not None:
        rows = list(ApprovalPolicy.objects.filter(tenant_id=tenant_id, action=action, site_id=None).order_by("min_value"))
    if not rows:
        return STRICT
    if value is None:  # not known: the strictest answer there is
        order = [ApprovalMode.NONE, ApprovalMode.REVIEW, ApprovalMode.BEFORE]
        return Rule(max((r.mode for r in rows), key=order.index), max(r.required_count for r in rows))
    fitting = [r for r in rows if r.min_value <= abs(value)]
    if not fitting:
        return STRICT
    return Rule(fitting[-1].mode, fitting[-1].required_count)


def set_policies(*, user, tenant_id, action: str, rows: list[dict], site_id=None) -> list[ApprovalPolicy]:
    """Replace the limits of one action (business-wide, or for one site)."""
    require_owner(user, tenant_id)
    made = []
    try:
        for row in rows:
            made.append(ApprovalPolicy(
                tenant_id=tenant_id, site_id=site_id, action=action, min_value=Decimal(str(row["min_value"])),
                mode=ApprovalMode(row["mode"]), required_count=int(row.get("required_count", 1)), updated_by=user))
    except (KeyError, ValueError, InvalidOperation, TypeError):
        raise InvalidPolicyException()
    values = [m.min_value for m in made]
    # Starting at zero leaves no amount without an answer.
    if (not made or any(not v.is_finite() or v < 0 or v > MAX_VALUE for v in values) or min(values) != 0
            or len(set(values)) != len(values) or any(not 1 <= m.required_count <= 5 for m in made)):
        raise InvalidPolicyException()
    with transaction.atomic():
        from tenants.models import Tenant

        modules.require(tenant_id, modules.of(action), modules.WRITE, hold=True)
        Tenant.objects.select_for_update(no_key=True).get(pk=tenant_id)  # one change of limits at a time
        old = ApprovalPolicy.objects.filter(tenant_id=tenant_id, site_id=site_id, action=action)
        before = [{"min_value": str(p.min_value), "mode": p.mode, "required_count": p.required_count}
                  for p in old.order_by("min_value")]
        old.delete()
        ApprovalPolicy.objects.bulk_create(made)
        audit.record(tenant_id=tenant_id, site_id=site_id, action="approval.policy", obj=made[0], actor=user,
                     before={"action": action, "rows": before},
                     after={"action": action, "rows": [
                         {"min_value": str(p.min_value), "mode": p.mode, "required_count": p.required_count}
                         for p in sorted(made, key=lambda p: p.min_value)]})
    return made


def _standing(row) -> list[ApprovalDecision]:
    """The approvals that still count. Someone who has since left, lost the right
    to approve here or (for their own request) the ownership no longer approves."""
    given = list(row.decisions.filter(approved=True).select_related("user").order_by("id"))
    hold_people(row.tenant_id, [d.user_id for d in given])
    return [d for d in given if d.user.is_active
            and (is_owner(d.user, row.tenant_id) if d.user_id == row.requested_by_id
                 else allowed(d.user, row.tenant_id, row.site_id, row.action, DECIDE))]


def ask(*, user, tenant_id, site_id, action, object_id, content_hash, value, reason, required_count=1) -> ApprovalRequest:
    """The caller has already checked that ``user`` may do the thing itself."""
    if not (reason or "").strip():
        raise ReasonRequiredException()
    with transaction.atomic():
        modules.require(tenant_id, modules.of(action), modules.WRITE, hold=True)
        now = timezone.now()
        # A request nobody answered in time makes room for a new one.
        ApprovalRequest.objects.filter(
            object_id=object_id, status__in=[ApprovalStatus.PENDING, ApprovalStatus.APPROVED], expires_at__lte=now,
        ).update(status=ApprovalStatus.CANCELLED, closed_at=now)
        # So does an approval that no longer counts (see ``use``).
        spent = ApprovalRequest.objects.select_for_update().filter(
            tenant_id=tenant_id, object_id=object_id, status=ApprovalStatus.APPROVED).first()
        if spent and len(_standing(spent)) < required_count:
            spent.status, spent.closed_at = ApprovalStatus.CANCELLED, now
            spent.save(update_fields=["status", "closed_at"])
        try:
            with transaction.atomic():
                return ApprovalRequest.objects.create(
                    tenant_id=tenant_id, site_id=site_id, action=action, object_id=object_id,
                    content_hash=content_hash, value=value, reason=reason.strip(), required_count=required_count,
                    requested_by=user, expires_at=now + VALID_FOR)
        except IntegrityError:
            open_one = ApprovalRequest.objects.filter(
                tenant_id=tenant_id, object_id=object_id,
                status__in=[ApprovalStatus.PENDING, ApprovalStatus.APPROVED]).first()
            if open_one and open_one.content_hash == content_hash and open_one.requested_by_id == user.pk:
                return open_one  # the same request sent twice
            raise ApprovalClosedException()


def _locked(tenant_id, request_id) -> ApprovalRequest:
    row = ApprovalRequest.objects.select_for_update().filter(tenant_id=tenant_id, pk=request_id).first()
    if row is None:
        raise ApprovalNotFoundException()
    return row


def decide(*, user, tenant_id, request_id, approve: bool, note: str = "") -> ApprovalRequest:
    note = (note or "").strip()
    with transaction.atomic():
        row = _locked(tenant_id, request_id)
        modules.require(tenant_id, modules.of(row.action), modules.WRITE, hold=True)
        hold_people(tenant_id, [user.pk])
        if not allowed(user, tenant_id, row.site_id, row.action, DECIDE):
            raise PermissionDeniedException()
        own = row.requested_by_id == user.pk
        if own and approve and not is_owner(user, tenant_id):
            raise SelfApprovalException()
        if not approve and not note:
            raise ReasonRequiredException()
        earlier = row.decisions.filter(user=user).first()
        if earlier and earlier.approved == approve:
            return row  # the same answer sent twice
        if earlier or row.status != ApprovalStatus.PENDING or row.expires_at <= timezone.now():
            raise ApprovalClosedException()
        ApprovalDecision.objects.create(request=row, user=user, approved=approve, note=note, own_request=own)
        if not approve:
            row.status = ApprovalStatus.REJECTED
        elif len(_standing(row)) >= row.required_count:
            row.status = ApprovalStatus.APPROVED
        if row.status != ApprovalStatus.PENDING:
            row.closed_at = timezone.now()
            row.save(update_fields=["status", "closed_at"])
        return row


def withdraw(*, user, tenant_id, request_id) -> ApprovalRequest:
    with transaction.atomic():
        row = _locked(tenant_id, request_id)
        modules.require(tenant_id, modules.of(row.action), modules.WRITE, hold=True)
        if row.requested_by_id != user.pk and not is_owner(user, tenant_id):
            raise PermissionDeniedException()
        if row.status not in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED):
            raise ApprovalClosedException()
        row.status, row.closed_at = ApprovalStatus.CANCELLED, timezone.now()
        row.save(update_fields=["status", "closed_at"])
        audit.record(tenant_id=tenant_id, site_id=row.site_id, action="approval.withdraw", obj=row, actor=user)
        return row


def use(*, tenant_id, site_id, action, object_id, content_hash, required_count: int):
    """Spend the approval in the transaction of the work it allows. Returns who
    approved. Anything that does not fit exactly counts as not approved."""
    row = (ApprovalRequest.objects.select_for_update()
           .filter(tenant_id=tenant_id, object_id=object_id, status=ApprovalStatus.APPROVED).first())
    if (row is None or row.site_id != site_id or row.action != action or row.content_hash != content_hash
            or row.expires_at <= timezone.now()):
        raise ApprovalRequiredException()
    approvals = _standing(row)
    # Someone may have lost the right to approve, or the limits were tightened.
    if len(approvals) < required_count:
        raise ApprovalRequiredException()
    row.status = ApprovalStatus.USED
    row.save(update_fields=["status"])
    return approvals[-1].user
