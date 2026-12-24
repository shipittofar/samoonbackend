"""A table for permissions given to one person at one branch. Only adds: older
code does not know the table and gives nobody anything because of it.

Going back would throw away who was given what. It stops once the table was
used; the older code does not need it gone."""
import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


def nothing(apps, schema_editor):
    pass


def only_if_never_used(apps, schema_editor):
    get = apps.get_model
    if get("access", "BranchPermission").objects.exists() or get("access", "PermissionAudit").objects.filter(
            action__startswith="branch_permission.").exists():
        raise RuntimeError(
            "Permissions were given per branch already; going back would delete them. Nothing was changed. "
            "To run the previous version of the code, leave the database as it is.")


class Migration(migrations.Migration):

    dependencies = [
        ('access', '0022_inventory_roles'),
        ('tenants', '0038_money_18_digits'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AlterField(
            model_name='permissionaudit',
            name='action',
            field=models.CharField(choices=[('role.created', 'Role created'), ('role.updated', 'Role updated'), ('role.deleted', 'Role deleted'), ('assignment.created', 'Assignment created'), ('assignment.updated', 'Assignment updated'), ('assignment.revoked', 'Assignment revoked'), ('override.created', 'Override created'), ('override.updated', 'Override updated'), ('override.removed', 'Override removed'), ('branch_permission.given', 'Branch permission given'), ('branch_permission.ended', 'Branch permission ended'), ('role.permissions_changed', 'Role permissions changed'), ('ownership.transferred', 'Ownership transferred'), ('membership.added', 'Membership added'), ('membership.status_changed', 'Membership status changed'), ('membership.removed', 'Membership removed'), ('tenant.deactivated', 'Tenant deactivated')], max_length=64),
        ),
        migrations.CreateModel(
            name='BranchPermission',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('branch', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='+', to='tenants.branch')),
                ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('membership', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='branch_permissions', to='access.staffmembership')),
                ('permission', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='+', to='access.permission')),
            ],
            options={
                'db_table': 'branch_permission',
                'constraints': [models.UniqueConstraint(fields=('membership', 'branch', 'permission'), name='unique_branch_permission')],
            },
        ),
        migrations.RunPython(nothing, only_if_never_used),
    ]
