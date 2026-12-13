"""Managers open the kitchen display and move orders on it (kitchen.view, kitchen.manage)."""
from django.db import migrations

GRANTS = {"manager": ("kitchen.view", "kitchen.manage")}


def seed(apps, schema_editor):
    Permission = apps.get_model("access", "Permission")
    Role = apps.get_model("access", "Role")
    RolePermission = apps.get_model("access", "RolePermission")
    for role in Role.objects.filter(slug__in=list(GRANTS)):
        for permission in Permission.objects.filter(slug__in=GRANTS[role.slug]):
            RolePermission.objects.get_or_create(role=role, permission=permission)

    from access.constants.rbac_cache import bust_rbac_catalog_caches

    bust_rbac_catalog_caches()


def unseed(apps, schema_editor):
    RolePermission = apps.get_model("access", "RolePermission")
    for role_slug, slugs in GRANTS.items():
        RolePermission.objects.filter(role__slug=role_slug, permission__slug__in=slugs).delete()


class Migration(migrations.Migration):
    dependencies = [("access", "0020_seed_billing_permission")]

    operations = [migrations.RunPython(seed, unseed)]
