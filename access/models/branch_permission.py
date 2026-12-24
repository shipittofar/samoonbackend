import uuid

from django.conf import settings
from django.db import models


class BranchPermission(models.Model):
    """An extra permission for one person at one branch. Never a role, never
    "all branches", and it ends when the person stops working at the branch
    (``access.services.branch_permission_bll``)."""

    effect = "allow"  # read by rbac_bll next to PermissionOverride

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    membership = models.ForeignKey("access.StaffMembership", on_delete=models.CASCADE, related_name="branch_permissions")
    branch = models.ForeignKey("tenants.Branch", on_delete=models.CASCADE, related_name="+")
    permission = models.ForeignKey("access.Permission", on_delete=models.CASCADE, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "branch_permission"
        constraints = [
            models.UniqueConstraint(fields=["membership", "branch", "permission"], name="unique_branch_permission"),
        ]

    def __str__(self) -> str:
        return f"{self.membership_id} @ {self.branch_id} -> {self.permission.slug}"
