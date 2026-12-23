from bizcore.models import BusinessAudit


def record(*, tenant_id, action, obj, actor, reason="", before=None, after=None, site_id=None, approved_by=None):
    """One line of history. Call it inside the transaction of the change itself."""
    return BusinessAudit.objects.create(
        tenant_id=tenant_id, site_id=site_id, actor=actor, approved_by=approved_by, action=action,
        object_type=obj._meta.db_table, object_id=str(obj.pk), reason=reason, before=before or {}, after=after or {},
    )
