from __future__ import annotations

from access.models import PermissionAudit, PermissionAuditAction


def given_as(actor_id, tenant_id) -> str | None:
    """In what capacity the person acted: owner, superuser, or their role."""
    from access.services.grant_scope import GrantScope
    from accounts.models import User

    actor = User.objects.filter(pk=actor_id).first() if actor_id else None
    return GrantScope(actor=actor, tenant_id=tenant_id).standing() if actor else None


def assignment_state(assignment) -> dict:
    """What a role grant gives, where and until when."""
    return {
        "role_slug": assignment.role.slug,
        "status": assignment.status,
        "mode": assignment.mode,
        "all_locations": assignment.all_locations,
        "branch_ids": sorted(str(b) for b in assignment.locations.values_list("branch_id", flat=True)),
        "valid_from": assignment.valid_from.isoformat() if assignment.valid_from else None,
        "valid_until": assignment.valid_until.isoformat() if assignment.valid_until else None,
    }


class PermissionAuditBusinessLogicLayer:
    @staticmethod
    def _audit_metadata(**kwargs) -> dict:
        return {key: value for key, value in kwargs.items() if value is not None}

    @staticmethod
    def record(
        *,
        action: str,
        tenant_id,
        actor_id=None,
        membership_id=None,
        assignment_id=None,
        permission_id=None,
        metadata: dict | None = None,
    ) -> PermissionAudit:
        return PermissionAudit.objects.create(
            action=action,
            tenant_id=tenant_id,
            actor_id=actor_id,
            membership_id=membership_id,
            assignment_id=assignment_id,
            permission_id=permission_id,
            metadata=metadata or {},
        )

    def record_role_created(self, *, role, actor_id) -> PermissionAudit:
        return self.record(
            action=PermissionAuditAction.ROLE_CREATED,
            tenant_id=None,
            actor_id=actor_id,
            metadata=self._audit_metadata(
                role_id=str(role.id),
                role_slug=role.slug,
                new_value={
                    "name": role.name,
                    "slug": role.slug,
                    "system_role": role.system_role,
                },
            ),
        )

    def record_role_deleted(self, *, role, actor_id) -> PermissionAudit:
        return self.record(
            action=PermissionAuditAction.ROLE_DELETED,
            tenant_id=None,
            actor_id=actor_id,
            metadata=self._audit_metadata(
                role_id=str(role.id),
                role_slug=role.slug,
                old_value={
                    "name": role.name,
                    "slug": role.slug,
                    "system_role": role.system_role,
                },
            ),
        )

    def record_assignment_created(self, *, assignment, actor_id) -> PermissionAudit:
        membership = assignment.membership
        return self.record(
            action=PermissionAuditAction.ASSIGNMENT_CREATED,
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=assignment.membership_id,
            assignment_id=assignment.id,
            metadata=self._audit_metadata(
                target_user=str(membership.user_id),
                role_id=str(assignment.role_id),
                role_slug=assignment.role.slug,
                status=assignment.status,
                given_as=given_as(actor_id, membership.tenant_id),
                new_value=assignment_state(assignment),
            ),
        )

    def record_assignment_updated(self, *, assignment, actor_id, metadata=None) -> PermissionAudit:
        membership = assignment.membership
        base = {
            "target_user": str(membership.user_id),
            "role_id": str(assignment.role_id),
            "role_slug": assignment.role.slug,
            "status": assignment.status,
            "given_as": given_as(actor_id, membership.tenant_id),
        }
        if metadata:
            base.update(metadata)
        return self.record(
            action=PermissionAuditAction.ASSIGNMENT_UPDATED,
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=assignment.membership_id,
            assignment_id=assignment.id,
            metadata=base,
        )

    def record_assignment_revoked(self, *, assignment, actor_id, previous_status="active") -> PermissionAudit:
        membership = assignment.membership
        return self.record(
            action=PermissionAuditAction.ASSIGNMENT_REVOKED,
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=assignment.membership_id,
            assignment_id=assignment.id,
            metadata=self._audit_metadata(
                target_user=str(membership.user_id),
                role_id=str(assignment.role_id),
                role_slug=assignment.role.slug,
                given_as=given_as(actor_id, membership.tenant_id),
                old_value={**assignment_state(assignment), "status": previous_status},
                new_value={"status": assignment.status},
            ),
        )

    def record_override_created(self, *, override, actor_id) -> PermissionAudit:
        membership = override.membership
        return self.record(
            action=PermissionAuditAction.OVERRIDE_CREATED,
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=override.membership_id,
            permission_id=override.permission_id,
            metadata=self._audit_metadata(
                target_user=str(membership.user_id),
                permission_slug=override.permission.slug,
                given_as=given_as(actor_id, membership.tenant_id),
                new_value={"effect": override.effect},
            ),
        )

    def record_override_updated(self, *, override, actor_id, previous_effect) -> PermissionAudit:
        membership = override.membership
        return self.record(
            action=PermissionAuditAction.OVERRIDE_UPDATED,
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=override.membership_id,
            permission_id=override.permission_id,
            metadata=self._audit_metadata(
                target_user=str(membership.user_id),
                permission_slug=override.permission.slug,
                given_as=given_as(actor_id, membership.tenant_id),
                old_value={"effect": previous_effect},
                new_value={"effect": override.effect},
            ),
        )

    def record_override_removed(self, *, override, actor_id) -> PermissionAudit:
        membership = override.membership
        return self.record(
            action=PermissionAuditAction.OVERRIDE_REMOVED,
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=override.membership_id,
            permission_id=override.permission_id,
            metadata=self._audit_metadata(
                target_user=str(membership.user_id),
                permission_slug=override.permission.slug,
                given_as=given_as(actor_id, membership.tenant_id),
                old_value={"effect": override.effect},
            ),
        )

    def record_branch_permission(self, *, row, actor_id, given: bool, why: str | None = None) -> PermissionAudit:
        membership = row.membership
        state = {"branch_id": str(row.branch_id), "given_by": str(row.created_by_id)}
        return self.record(
            action=(PermissionAuditAction.BRANCH_PERMISSION_GIVEN if given
                    else PermissionAuditAction.BRANCH_PERMISSION_ENDED),
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=row.membership_id,
            permission_id=row.permission_id,
            metadata=self._audit_metadata(
                target_user=str(membership.user_id),
                permission_slug=row.permission.slug,
                branch_id=str(row.branch_id),
                given_as=given_as(actor_id, membership.tenant_id),
                reason=why,
                **{"new_value" if given else "old_value": state},
            ),
        )

    def record_role_permissions_changed(
        self,
        *,
        role,
        actor_id,
        permission_ids: list,
        previous_permission_ids: list | None = None,
        tenant_id=None,
    ) -> PermissionAudit:
        return self.record(
            action=PermissionAuditAction.ROLE_PERMISSIONS_CHANGED,
            tenant_id=tenant_id,
            actor_id=actor_id,
            metadata=self._audit_metadata(
                role_id=str(role.id),
                role_slug=role.slug,
                old_value=(
                    {"permission_ids": [str(pid) for pid in previous_permission_ids]}
                    if previous_permission_ids is not None
                    else None
                ),
                new_value={"permission_ids": [str(pid) for pid in permission_ids]},
            ),
        )

    def record_ownership_transfer(
        self,
        *,
        tenant_id,
        actor_id,
        old_owner_id,
        new_owner_id,
    ) -> PermissionAudit:
        return self.record(
            action=PermissionAuditAction.OWNERSHIP_TRANSFERRED,
            tenant_id=tenant_id,
            actor_id=actor_id,
            metadata=self._audit_metadata(
                old_owner=str(old_owner_id),
                new_owner=str(new_owner_id),
                old_value={"owner_id": str(old_owner_id)},
                new_value={"owner_id": str(new_owner_id)},
            ),
        )

    def record_membership_added(self, *, membership, actor_id=None) -> PermissionAudit:
        return self.record(
            action=PermissionAuditAction.MEMBERSHIP_ADDED,
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=membership.id,
            metadata=self._audit_metadata(
                target_user=str(membership.user_id),
                given_as=given_as(actor_id, membership.tenant_id),
                new_value={"status": membership.status},
            ),
        )

    def record_membership_status(self, *, membership, previous_status, actor_id=None) -> PermissionAudit:
        return self.record(
            action=PermissionAuditAction.MEMBERSHIP_STATUS_CHANGED,
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=membership.id,
            metadata=self._audit_metadata(
                target_user=str(membership.user_id),
                given_as=given_as(actor_id, membership.tenant_id),
                old_value={"status": previous_status},
                new_value={"status": membership.status},
            ),
        )

    def record_membership_removed(self, *, membership, actor_id=None) -> PermissionAudit:
        return self.record(
            action=PermissionAuditAction.MEMBERSHIP_REMOVED,
            tenant_id=membership.tenant_id,
            actor_id=actor_id,
            membership_id=membership.id,
            metadata=self._audit_metadata(
                target_user=str(membership.user_id),
                old_value={"status": "active"},
                new_value={"status": membership.status},
            ),
        )

    def record_tenant_deactivated(
        self,
        *,
        tenant,
        actor_id=None,
        previous_status=None,
        previous_is_active=None,
    ) -> PermissionAudit:
        return self.record(
            action=PermissionAuditAction.TENANT_DEACTIVATED,
            tenant_id=tenant.id,
            actor_id=actor_id,
            metadata=self._audit_metadata(
                old_value={"status": previous_status, "is_active": previous_is_active},
                new_value={"status": tenant.status, "is_active": tenant.is_active},
            ),
        )


permission_audit_bll = PermissionAuditBusinessLogicLayer()
