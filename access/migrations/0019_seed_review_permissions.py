"""reviews.view / reviews.manage (reviews app) and the roles that get them."""
from django.db import migrations

from access.constants.rbac_seed import PERMISSIONS, ROLE_PERMISSIONS

SLUGS = ("reviews.view", "reviews.manage")


def seed(apps, schema_editor):
    Permission = apps.get_model("access", "Permission")
    Role = apps.get_model("access", "Role")
    RolePermission = apps.get_model("access", "RolePermission")
    for resource, action, slug, description in PERMISSIONS:
        if slug in SLUGS:
            Permission.objects.update_or_create(
                slug=slug, defaults={"resource": resource, "action": action, "description": description}
            )
    for role in Role.objects.filter(slug__in=list(ROLE_PERMISSIONS)):
        for slug in SLUGS:
            if slug in ROLE_PERMISSIONS[role.slug]:
                RolePermission.objects.get_or_create(role=role, permission=Permission.objects.get(slug=slug))

    from access.constants.rbac_cache import bust_rbac_catalog_caches

    bust_rbac_catalog_caches()


def unseed(apps, schema_editor):
    apps.get_model("access", "RolePermission").objects.filter(permission__slug__in=SLUGS).delete()
    apps.get_model("access", "Permission").objects.filter(slug__in=SLUGS).delete()


class Migration(migrations.Migration):
    dependencies = [("access", "0018_lifecycle_fk_safety")]

    operations = [migrations.RunPython(seed, unseed)]
