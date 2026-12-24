"""Switching a module on and off, and refusing work while it is not on."""
from __future__ import annotations

from django.db import connection, transaction

from access.authorization.platform import is_platform_superuser
from bizcore.errors import (
    ModuleNotReadyException, ModuleOffException, ModuleTransitionException, ReasonRequiredException,
    VersionConflictException,
)
from bizcore.models import ApprovalPolicy, BusinessModule, Module, ModuleStatus as S
from bizcore.services import audit
from bizcore.services.authorization import require_owner
from bizcore.services.idempotency import once
from core.exceptions import PermissionDeniedException

READ = (S.SETUP, S.ACTIVE, S.PAUSED)
WRITE = (S.SETUP, S.ACTIVE)

# A working module is paused before it is switched off, so nobody turns it off
# in the middle of a day by one click. Nothing is ever deleted.
MOVES = {
    S.OFF: {S.SETUP},
    S.SETUP: {S.ACTIVE, S.OFF},
    S.ACTIVE: {S.PAUSED},
    S.PAUSED: {S.ACTIVE, S.OFF},
}

# Limits the owner must have decided: the platform cannot guess what a "large"
# amount is for a business.
LIMITS_NEEDED = {Module.INVENTORY: {"inventory.waste", "inventory.count_adjust", "inventory.cost_correction"}}


def status_of(tenant_id, module: str) -> str:
    row = BusinessModule.objects.filter(tenant_id=tenant_id, module=module).values_list("status", flat=True).first()
    return row or S.OFF


def require(tenant_id, module: str, allow=READ, *, hold: bool = False) -> str:
    """The module's status, or an error when it is not one of ``allow``.

    ``hold``: keep it that way until the transaction ends. Others may write at
    the same time, but switching it off waits for them."""
    if hold and connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("select status from biz_module where tenant_id = %s and module = %s for share",
                           [tenant_id, module])
            row = cursor.fetchone()
        status = row[0] if row else S.OFF
    else:
        status = status_of(tenant_id, module)
    if status not in allow:
        raise ModuleOffException()
    return status


def of(action: str) -> str:
    """"inventory.waste" belongs to "inventory"."""
    return action.partition(".")[0]


def readable(tenant_id) -> list[str]:
    """The modules whose records may be looked at now; an error when there is none."""
    found = list(BusinessModule.objects.filter(tenant_id=tenant_id, status__in=READ).values_list("module", flat=True))
    if not found:
        raise ModuleOffException()
    return found


def set_status(*, user, tenant_id, module: str, status: str, reason: str, version: int, key: str) -> BusinessModule:
    require_owner(user, tenant_id)
    reason = (reason or "").strip()
    if not reason:
        raise ReasonRequiredException()

    def run():
        BusinessModule.objects.bulk_create([BusinessModule(tenant_id=tenant_id, module=module)], ignore_conflicts=True)
        row = BusinessModule.objects.select_for_update().get(tenant_id=tenant_id, module=module)
        if row.version != version:
            raise VersionConflictException()
        if status not in MOVES[row.status]:
            raise ModuleTransitionException()
        # Until it is offered to everyone, Samoon opens it per business.
        if row.status == S.OFF and not is_platform_superuser(user):
            raise PermissionDeniedException()
        if status == S.ACTIVE:
            decided = set(ApprovalPolicy.objects.filter(tenant_id=tenant_id, site_id=None).values_list("action", flat=True))
            missing = LIMITS_NEEDED.get(module, set()) - decided
            if missing:
                raise ModuleNotReadyException(missing)
        before = row.status
        row.status, row.version, row.changed_by = status, row.version + 1, user
        row.save()
        audit.record(tenant_id=tenant_id, action="module.status", obj=row, actor=user, reason=reason,
                     before={"status": before}, after={"status": status})
        return row

    with transaction.atomic():
        return once(tenant_id=tenant_id, actor=user, action=f"module.{module}", key=key,
                    payload={"status": status, "reason": reason, "version": version},
                    run=run, load=lambda pk: BusinessModule.objects.get(pk=pk))
