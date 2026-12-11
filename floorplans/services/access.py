"""Who may see and change floor plans in the console."""
from access.authorization.console_workspace import (
    RESERVATIONS_CONSOLE_PERMISSIONS,
    authorize_console_branch,
    user_has_console_permissions,
)
from core.exceptions import PermissionDeniedException
from tenants.models import Branch

VIEW = RESERVATIONS_CONSOLE_PERMISSIONS
# Like the rest of a branch's setup (appointments providers, settings).
EDIT = ("settings.manage", "branches.manage")


def branch_for(*, user, tenant_id, branch_id, edit: bool) -> Branch:
    return authorize_console_branch(
        user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=EDIT if edit else VIEW
    )


def can_edit(*, user, tenant_id, branch_id) -> bool:
    return user_has_console_permissions(user=user, tenant_id=tenant_id, branch_id=branch_id, permission_slugs=EDIT)


def viewable_branches(*, user, tenant_id) -> list[Branch]:
    branches = [
        b for b in Branch.objects.filter(tenant_id=tenant_id).order_by("created_at", "name")
        if user_has_console_permissions(user=user, tenant_id=tenant_id, branch_id=b.id, permission_slugs=VIEW)
    ]
    if not branches:
        raise PermissionDeniedException()
    return branches
