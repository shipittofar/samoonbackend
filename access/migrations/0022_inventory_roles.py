"""Stock permissions, and the inventory manager and storekeeper roles."""
from django.db import migrations, models

from access.constants.rbac_seed import PERMISSIONS, ROLE_PERMISSIONS, ROLES

RESOURCES = ("inventory", "suppliers", "approvals")
NEW_ROLES = ("inventory_manager", "storekeeper")


def seed(apps, schema_editor):
    Permission = apps.get_model("access", "Permission")
    Role = apps.get_model("access", "Role")
    RolePermission = apps.get_model("access", "RolePermission")
    ids = {}
    for resource, action, slug, description in PERMISSIONS:
        if resource in RESOURCES:
            ids[slug] = Permission.objects.update_or_create(
                slug=slug, defaults={"resource": resource, "action": action, "description": description})[0].pk
    for role in ROLES:
        if role["slug"] in NEW_ROLES:
            Role.objects.update_or_create(slug=role["slug"], defaults={k: role[k] for k in ("name", "description", "system_role")})
    for role in Role.objects.filter(slug__in=list(ROLE_PERMISSIONS)):
        for slug in ROLE_PERMISSIONS[role.slug]:
            if slug in ids:
                RolePermission.objects.get_or_create(role=role, permission_id=ids[slug])
            elif role.slug in NEW_ROLES:  # an older permission the new role also needs
                RolePermission.objects.get_or_create(role=role, permission=Permission.objects.get(slug=slug))

    from access.constants.rbac_cache import bust_rbac_catalog_caches

    bust_rbac_catalog_caches()


def unseed(apps, schema_editor):
    apps.get_model("access", "RolePermission").objects.filter(permission__resource__in=RESOURCES).delete()
    apps.get_model("access", "Permission").objects.filter(resource__in=RESOURCES).delete()
    # Refuses (PROTECT) while someone still has one of these roles.
    apps.get_model("access", "Role").objects.filter(slug__in=NEW_ROLES).delete()


class Migration(migrations.Migration):
    dependencies = [("access", "0021_manager_kitchen_permissions")]

    operations = [
        migrations.AlterField(
            model_name="role",
            name="slug",
            field=models.CharField(
                choices=[
                    ("owner", "Owner"), ("admin", "Admin"), ("manager", "Manager"), ("cashier", "Cashier"),
                    ("waiter", "Waiter"), ("kitchen", "Kitchen"), ("marketing", "Marketing"), ("support", "Support"),
                    ("inventory_manager", "Inventory manager"), ("storekeeper", "Storekeeper"),
                ],
                max_length=20, unique=True),
        ),
        migrations.AlterField(
            model_name="role",
            name="system_role",
            field=models.BooleanField(
                default=True,
                help_text="True for the seeded, code-owned roles. Custom (non-system) roles are not implemented in this epic."),
        ),
        migrations.RunPython(seed, unseed),
    ]
