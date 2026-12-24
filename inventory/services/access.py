"""Who may do what at a stock site. Every entry into inventory goes through
``authorize_site``; nothing trusts a site, item or lot id sent by a client."""
from __future__ import annotations

from django.db.models import Q
from django.utils import timezone

from access.services.grant_scope import STAFF_MANAGE
from access.models import AssignmentMode, AssignmentStatus, PermissionOverride, RolePermission, StaffAssignment
from access.models import StaffMembershipStatus
from access.constants.tenant_eligibility import is_tenant_rbac_eligible
from bizcore.models import Module
from bizcore.services import modules
from bizcore.services.authorization import is_owner
from core.exceptions import PermissionDeniedException
from inventory.errors import SiteNotFoundException
from inventory.models import StockSite

VIEW = "inventory.view"
VIEW_COST = "inventory.view_cost"
# What a read-only assignment keeps of its role.
READ_ONLY = {VIEW, VIEW_COST, "inventory.export", "suppliers.view"}


def _reaching(user, tenant_id, site: StockSite):
    """The person's assignments, in force right now, that reach this very site."""
    now = timezone.now()
    rows = StaffAssignment.objects.filter(
        membership__user_id=user.pk, membership__tenant_id=tenant_id,
        membership__status=StaffMembershipStatus.ACTIVE, status=AssignmentStatus.ACTIVE,
    ).filter(Q(valid_from=None) | Q(valid_from__lte=now), Q(valid_until=None) | Q(valid_until__gt=now))
    if site.branch_id:
        rows = rows.filter(Q(all_locations=True) | Q(locations__branch_id=site.branch_id))
    else:  # a central store is given by name, also to people of "all branches"
        rows = rows.filter(stock_sites__site_id=site.pk)
    return rows.distinct()


def permissions_at(user, site: StockSite) -> set[str]:
    """The person's permissions at this site (staff only; owners: ``is_owner``)."""
    if not is_tenant_rbac_eligible(site.tenant):
        return set()
    reaching = list(_reaching(user, site.tenant_id, site).values_list("role_id", "mode", "membership_id"))
    if not reaching:
        return set()  # an extra permission never opens a site the person has no role at
    slugs: set[str] = set()
    for mode in {m for _, m, _ in reaching}:
        found = set(RolePermission.objects.filter(role_id__in=[r for r, m, _ in reaching if m == mode])
                    .values_list("permission__slug", flat=True))
        slugs |= found & READ_ONLY if mode == AssignmentMode.READ else found
    overrides = dict(PermissionOverride.objects.filter(membership_id=reaching[0][2])
                     .values_list("permission__slug", "effect"))
    slugs |= {slug for slug, effect in overrides.items() if effect == "allow"}
    return slugs - {slug for slug, effect in overrides.items() if effect == "deny"}


def may(user, tenant_id, site_id, permission: str) -> bool:
    if is_owner(user, tenant_id):
        return True
    site = StockSite.objects.select_related("tenant__owner").filter(pk=site_id, tenant_id=tenant_id).first()
    return bool(site) and permission in permissions_at(user, site)


def authorize_site(user, tenant_id, site_id, permission: str, *, allow=modules.READ, hold=False) -> StockSite:
    """The site, if it belongs to this business, the module allows it and the
    person has this permission there. Another business's site does not exist."""
    site = StockSite.objects.select_related("tenant__owner", "pool").filter(pk=site_id, tenant_id=tenant_id).first()
    if site is None:
        raise SiteNotFoundException()
    if not is_owner(user, tenant_id) and permission not in permissions_at(user, site):
        raise PermissionDeniedException()
    modules.require(tenant_id, Module.INVENTORY, allow, hold=hold)
    return site


def may_decide_at_central(actor, assignment_ids, permissions: set[str]) -> bool:
    """For ``access.services.grant_scope``: someone else's role that also reaches
    a central store may be touched only by the owner, or by a person who has been
    given that store themselves, may manage staff there and holds what they give.
    Being a branch manager, or a manager of all branches, is not enough."""
    sites = StockSite.objects.select_related("tenant__owner").filter(access__assignment_id__in=assignment_ids).distinct()
    return all(is_owner(actor, s.tenant_id) or (permissions | {STAFF_MANAGE}) <= permissions_at(actor, s) for s in sites)


def visible_sites(user, tenant_id) -> list[StockSite]:
    sites = StockSite.objects.select_related("tenant__owner").filter(tenant_id=tenant_id).order_by("name")
    if is_owner(user, tenant_id):
        return list(sites)
    return [s for s in sites if VIEW in permissions_at(user, s)]
