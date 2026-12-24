from __future__ import annotations

from django.db import IntegrityError, transaction
from rest_framework.exceptions import ValidationError

from access.models import Permission, PermissionOverride, PermissionOverrideEffect, StaffMembership
from access.services import grant_scope
from access.services.permission_audit_bll import permission_audit_bll
from access.services.rbac_bll import rbac_bll
from core.exceptions import (
    PermissionDeniedException,
    PermissionNotFoundException,
    PermissionOverrideNotFoundException,
    StaffMembershipNotFoundException,
)

# Platform-level permissions: they act across all tenants, so no tenant-scoped
# grant (override) may carry them. Only Django superusers have them.
PLATFORM_ONLY_PERMISSION_SLUGS = frozenset({"rbac.manage_roles"})


class PermissionOverrideBusinessLogicLayer:
    def list_overrides(self, *, tenant_id, membership_id=None):
        queryset = PermissionOverride.objects.filter(
            membership__tenant_id=tenant_id,
        ).select_related("permission", "membership", "created_by")
        if membership_id is not None:
            queryset = queryset.filter(membership_id=membership_id)
        return queryset.order_by("-created_at")

    def create_override(
        self,
        *,
        tenant_id,
        membership_id,
        permission_id,
        effect: str,
        created_by_id,
    ) -> PermissionOverride:
        membership = self._get_membership_in_tenant_or_raise(
            tenant_id=tenant_id, membership_id=membership_id
        )
        permission = self._get_permission_or_raise(permission_id=permission_id)
        self._validate_effect(effect)
        self._refuse_by_branch(permission, effect)

        try:
            with transaction.atomic():
                self._assert_actor_may_set(
                    membership=membership,
                    permission=permission,
                    gives=effect == "allow",
                    actor_id=created_by_id,
                )
                override = PermissionOverride.objects.create(
                    membership=membership,
                    permission=permission,
                    effect=effect,
                    created_by_id=created_by_id,
                )
                permission_audit_bll.record_override_created(
                    override=override, actor_id=created_by_id
                )
        except IntegrityError as exc:
            raise ValidationError(
                {"permission_id": "An override for this permission already exists."}
            ) from exc

        rbac_bll.invalidate_effective_permissions_for_membership(membership)
        return self._reload_override(override.id)

    def update_override(
        self,
        *,
        tenant_id,
        override_id,
        effect: str,
        actor_id,
    ) -> PermissionOverride:
        override = self._get_override_in_tenant_or_raise(
            tenant_id=tenant_id, override_id=override_id
        )
        self._validate_effect(effect)
        self._refuse_by_branch(override.permission, effect)

        with transaction.atomic():
            self._assert_actor_may_set(
                membership=override.membership,
                permission=override.permission,
                gives=effect == "allow",
                actor_id=actor_id,
                override=override,
            )
            previous_effect = override.effect
            if effect != previous_effect:
                # Whoever set it last is the one it came from.
                override.effect = effect
                override.created_by_id = actor_id
                override.save(update_fields=["effect", "created_by", "updated_at"])
            permission_audit_bll.record_override_updated(
                override=override,
                actor_id=actor_id,
                previous_effect=previous_effect,
            )

        rbac_bll.invalidate_effective_permissions_for_membership(override.membership)
        return self._reload_override(override.id)

    def delete_override(
        self, *, tenant_id, override_id, actor_id, already_checked: bool = False
    ) -> None:
        """``already_checked``: part of removing the whole person."""
        override = self._get_override_in_tenant_or_raise(
            tenant_id=tenant_id, override_id=override_id
        )
        membership = override.membership

        with transaction.atomic():
            if not already_checked:
                self._assert_actor_may_set(
                    membership=membership,
                    permission=override.permission,
                    gives=override.effect == "deny",  # lifting a refusal gives something
                    actor_id=actor_id,
                    platform_only=False,
                    override=override,
                )
            permission_audit_bll.record_override_removed(
                override=override, actor_id=actor_id
            )
            override.delete()

        rbac_bll.invalidate_effective_permissions_for_membership(membership)

    @staticmethod
    def _assert_actor_may_set(
        *, membership, permission, gives: bool, actor_id, platform_only: bool = True, override=None
    ) -> None:
        """Guard against privilege escalation through overrides:
        - platform-only permissions are never granted per tenant;
        - the rest is ``grant_scope``: nobody changes their own permissions, and
          a permission is given only by someone who may pass it on wherever the
          person works.
        """
        if platform_only and permission.slug in PLATFORM_ONLY_PERMISSION_SLUGS:
            raise PermissionDeniedException(
                detail="This is a platform-level permission and cannot be granted inside a tenant."
            )
        if actor_id is None:
            raise PermissionDeniedException()
        grant_scope.lock_people(
            tenant_id=membership.tenant_id, membership_id=membership.id, actor_id=actor_id
        )
        if override is not None:  # as it is now that nobody else can change it
            override.refresh_from_db(fields=["effect", "created_by"])
        grant_scope.check_override(
            actor_id=actor_id,
            membership=membership,
            permission_slug=permission.slug,
            gives=gives,
            override=override,
        )

    @staticmethod
    def _refuse_by_branch(permission, effect: str) -> None:
        if effect == "allow" and permission.slug in grant_scope.BY_BRANCH:
            raise ValidationError({"permission_id": "This permission is given per branch, not as an extra permission."})

    @staticmethod
    def _validate_effect(effect: str) -> None:
        if effect not in PermissionOverrideEffect.values:
            raise ValidationError(
                {"effect": f"Must be one of: {', '.join(PermissionOverrideEffect.values)}."}
            )

    @staticmethod
    def _get_membership_in_tenant_or_raise(*, tenant_id, membership_id) -> StaffMembership:
        try:
            return StaffMembership.objects.get(id=membership_id, tenant_id=tenant_id)
        except StaffMembership.DoesNotExist as exc:
            raise StaffMembershipNotFoundException() from exc

    @staticmethod
    def _get_permission_or_raise(*, permission_id) -> Permission:
        try:
            return Permission.objects.get(id=permission_id)
        except Permission.DoesNotExist as exc:
            raise PermissionNotFoundException() from exc

    @staticmethod
    def _get_override_in_tenant_or_raise(*, tenant_id, override_id) -> PermissionOverride:
        override = (
            PermissionOverride.objects.select_related("membership", "permission")
            .filter(id=override_id, membership__tenant_id=tenant_id)
            .first()
        )
        if override is None:
            raise PermissionOverrideNotFoundException()
        return override

    @staticmethod
    def _reload_override(override_id) -> PermissionOverride:
        return (
            PermissionOverride.objects.select_related(
                "permission", "membership", "created_by"
            )
            .get(id=override_id)
        )


permission_override_bll = PermissionOverrideBusinessLogicLayer()
