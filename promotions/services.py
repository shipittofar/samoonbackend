"""Who may see and change a business's promotions, and which run right now."""
from __future__ import annotations

import uuid
from datetime import datetime

from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from core.utils.timezones import business_zone, zone_or_none
from promotions.models import Promotion

VIEW = "promotions.view"
MANAGE = "promotions.manage"


def tenant_from_request(request):
    """The business named by ``?tenantId=`` (the frontend's contract)."""
    from tenants.models import Tenant

    raw = request.query_params.get("tenantId") or request.query_params.get("tenant_id") or ""
    try:
        tenant_id = uuid.UUID(str(raw))
    except ValueError:
        raise ValidationError({"tenantId": "A valid business id is required."})
    tenant = Tenant.objects.filter(id=tenant_id).first()
    if tenant is None:
        raise NotFound("Business not found.")
    return tenant


def can(user, tenant_id, *slugs: str) -> bool:
    if not user or not user.is_authenticated:
        return False
    from access.authorization.tenant_access import TenantOwnerChecker
    from access.selectors.permission_dal import permission_selector

    if TenantOwnerChecker().is_owner(user=user, tenant_id=tenant_id):
        return True
    return permission_selector.user_has_permissions(
        user_id=user.id, tenant_id=tenant_id, permission_slugs=list(slugs), require_all=False
    )


def require(user, tenant_id, *slugs: str) -> None:
    if not can(user, tenant_id, *slugs):
        raise PermissionDenied(f"You do not have the required permission(s): {', '.join(slugs)}.")


def visible(user, tenant):
    """Staff with promotions.view/manage see every promotion; everyone else
    only the switched-on ones."""
    rows = Promotion.objects.filter(tenant=tenant)
    if not can(user, tenant.id, VIEW, MANAGE):
        rows = rows.filter(active=True)
    return rows


def get(user, tenant, promotion_id) -> Promotion:
    row = visible(user, tenant).filter(id=promotion_id).first()
    if row is None:
        raise NotFound("Promotion not found.")
    return row


def tenant_zone(tenant):
    """Zones belong to branches: the business's first active branch with a
    zone of its own, else the platform's zone."""
    for name in tenant.branches.filter(is_active=True).order_by("created_at").values_list("time_zone", flat=True):
        zone = zone_or_none(name)
        if zone:
            return zone
    return business_zone()


def is_running(promotion: Promotion, now: datetime | None = None, zone=None) -> bool:
    """Same rules as the frontend's isPromotionActive, on the business clock."""
    now = now or timezone.now()
    if not promotion.active or now < promotion.start_at:
        return False
    if promotion.end_at and now > promotion.end_at:
        return False
    local = timezone.localtime(now, zone or tenant_zone(promotion.tenant))
    if promotion.weekdays and local.isoweekday() not in promotion.weekdays:
        return False
    clock = local.time().replace(second=0, microsecond=0)
    if promotion.time_window_start and clock < promotion.time_window_start:
        return False
    if promotion.time_window_end and clock >= promotion.time_window_end:
        return False
    return True


def running(tenant, now: datetime | None = None) -> list[Promotion]:
    now = now or timezone.now()
    zone = tenant_zone(tenant)
    rows = Promotion.objects.filter(tenant=tenant, active=True, start_at__lte=now).filter(
        Q(end_at__isnull=True) | Q(end_at__gte=now)
    )
    return [p for p in rows if is_running(p, now, zone)]


def check_item_ids(tenant, ids: list[str]) -> list[str]:
    """Item ids must be this business's own (not deleted) menu items."""
    if not ids:
        return []
    from menu.models import MenuItem

    clean, bad = [], []
    for raw in ids:
        try:
            clean.append(str(uuid.UUID(str(raw))))
        except ValueError:
            bad.append(str(raw))
    if clean:
        found = {str(i) for i in MenuItem.objects.filter(id__in=clean, branch__tenant=tenant).values_list("id", flat=True)}
        bad += [i for i in clean if i not in found]
    if bad:
        raise ValidationError({"applicableItemIds": f"Unknown menu items: {', '.join(bad[:10])}"})
    return list(dict.fromkeys(clean))
