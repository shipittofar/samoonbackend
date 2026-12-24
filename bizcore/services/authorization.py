"""Who may do something at a site. Each module knows its own sites, so it
registers its answer here; bizcore never guesses (no answer = not allowed)."""
from __future__ import annotations

from access.authorization.platform import is_platform_superuser
from access.authorization.tenant_access import TenantOwnerChecker
from access.constants.tenant_eligibility import is_tenant_rbac_eligible
from access.models import StaffMembership
from bizcore.db import hold
from core.exceptions import PermissionDeniedException
from tenants.models import Tenant

_checks: dict[str, callable] = {}


def register(module: str, check) -> None:
    """``check(user, tenant_id, site_id, permission) -> bool``"""
    _checks[module] = check


def is_owner(user, tenant_id) -> bool:
    """The business's owner (not while the business is closed or suspended), or a
    platform superuser."""
    if is_platform_superuser(user):
        return True
    tenant = Tenant.objects.select_related("owner").filter(pk=tenant_id).first()
    return bool(tenant and is_tenant_rbac_eligible(tenant)
                and TenantOwnerChecker().is_owner(user=user, tenant_id=tenant_id))


def allowed(user, tenant_id, site_id, action: str, permission: str) -> bool:
    if is_owner(user, tenant_id):
        return True
    check = _checks.get(action.partition(".")[0])
    # Something for the whole business is the owner's.
    return bool(check and site_id and check(user, tenant_id, site_id, permission))


def hold_people(tenant_id, user_ids) -> None:
    """Keep these people's roles as they are until the transaction ends: whoever
    changes someone's roles or permissions locks the same row
    (``access.services.grant_scope.lock_people``)."""
    hold("staff_membership", StaffMembership.objects.filter(
        tenant_id=tenant_id, user_id__in=list(user_ids)).values_list("pk", flat=True))


def require_owner(user, tenant_id) -> None:
    if not is_owner(user, tenant_id):
        raise PermissionDeniedException()
