"""``payments.refund`` leaves every role, admin included: it is given to a person
at a branch (``BranchPermission``). Only owning the business still brings it.

* Forwards it stops, changing nothing, while somebody can refund somewhere only
  through a role, or through an extra permission without a branch, and nobody
  has decided about them: that is the business's decision, not a migration's.
  See ``manage.py refund_access``.
* On PostgreSQL two guards then hold, whatever version of the code is running:
  the permission stays out of roles and general extra permissions, and money
  given back in somebody's name is refused unless that person may give refunds
  at the order's branch (a version that returns it with every cancellation
  included).
* Backwards it never gives the permission back to a role, and the guards stay."""
from django.db import migrations
from django.db.models import F, Q
from django.utils import timezone

REFUND = "payments.refund"
OWNER = "owner"  # not given to anybody: it stands for owning the business

GUARD = """
CREATE OR REPLACE FUNCTION refund_by_name_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM permission WHERE id = NEW.permission_id AND slug = 'payments.refund') THEN
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME = 'role_permission' THEN
        -- A role that is not there yet (loading a dump) is caught by its foreign key.
        IF NOT EXISTS (SELECT 1 FROM role WHERE id = NEW.role_id AND slug <> 'owner') THEN
            RETURN NEW;
        END IF;
    ELSIF NEW.effect <> 'allow' THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'payments.refund is given to a person at a branch, not through a role or a general extra permission'
        USING ERRCODE = 'check_violation';
END $$;
DROP TRIGGER IF EXISTS refund_by_name ON role_permission;
CREATE TRIGGER refund_by_name BEFORE INSERT OR UPDATE ON role_permission
    FOR EACH ROW EXECUTE FUNCTION refund_by_name_guard();
DROP TRIGGER IF EXISTS refund_by_name ON permission_override;
CREATE TRIGGER refund_by_name BEFORE INSERT OR UPDATE ON permission_override
    FOR EACH ROW EXECUTE FUNCTION refund_by_name_guard();

-- The last line behind orders.services.payments.may_refund, not a copy of it:
-- the dates of a role and whether the person still works there are checked there.
CREATE OR REPLACE FUNCTION refund_allowed(person uuid, for_order uuid) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM users WHERE id = person AND is_superuser AND is_active)
        -- A customer who cancels gets their own money back.
        OR EXISTS (SELECT 1 FROM "order" WHERE id = for_order AND customer_id = person AND status = 'cancelled')
        OR EXISTS (
            SELECT 1 FROM "order" o JOIN branch b ON b.id = o.branch_id JOIN tenant t ON t.id = b.tenant_id
            JOIN owner w ON w.id = t.owner_id WHERE o.id = for_order AND w.user_id = person)
        OR EXISTS (
            SELECT 1 FROM "order" o JOIN branch_permission g ON g.branch_id = o.branch_id
            JOIN permission p ON p.id = g.permission_id AND p.slug = 'payments.refund'
            JOIN staff_membership m ON m.id = g.membership_id AND m.status = 'active' AND m.user_id = person
            WHERE o.id = for_order AND NOT EXISTS (
                SELECT 1 FROM permission_override x
                WHERE x.membership_id = m.id AND x.permission_id = p.id AND x.effect = 'deny'))
$$;
CREATE OR REPLACE FUNCTION refund_money_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE person uuid;
BEGIN
    IF TG_TABLE_NAME = 'order_refund' THEN
        person := NEW.refunded_by_id;
        -- Wallet money was judged when it moved. This row only records it, for
        -- old orders perhaps years later (orders.services.payment_backfill).
        IF EXISTS (SELECT 1 FROM wallet_ledgertransaction w WHERE w.order_id = NEW.order_id
                   AND w.kind = 'order_refund' AND w.created_by_id IS NOT DISTINCT FROM person) THEN
            RETURN NEW;
        END IF;
    ELSE
        person := NEW.created_by_id;
        -- Versions before this one gave the money back without a name when the
        -- order was cancelled in the Django admin.
        IF person IS NULL AND EXISTS (SELECT 1 FROM order_status_history h
                                      WHERE h.order_id = NEW.order_id AND h.note = 'Cancelled in Django Admin') THEN
            RAISE EXCEPTION 'a refund after a cancellation in the Django admin needs the name of who gives it'
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    -- Nobody's name: the system itself (an order nobody accepted).
    IF person IS NULL OR refund_allowed(person, NEW.order_id) THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'this person may not give refunds at the branch of this order'
        USING ERRCODE = 'check_violation';
END $$;
DROP TRIGGER IF EXISTS refund_by_name ON order_refund;
CREATE TRIGGER refund_by_name BEFORE INSERT ON order_refund
    FOR EACH ROW EXECUTE FUNCTION refund_money_guard();
DROP TRIGGER IF EXISTS refund_by_name ON wallet_ledgertransaction;
CREATE TRIGGER refund_by_name BEFORE INSERT ON wallet_ledgertransaction
    FOR EACH ROW WHEN (NEW.kind = 'order_refund') EXECUTE FUNCTION refund_money_guard();
"""


def open_places(apps) -> dict:
    """``{membership id: places}``: where someone could refund before and will
    not without a decision. ``places``: branch ids, or None for all branches."""
    get = apps.get_model
    holding = set(get("access", "RolePermission").objects.filter(permission__slug=REFUND).values_list("role_id", flat=True))
    named = set(get("access", "PermissionOverride").objects.filter(
        permission__slug=REFUND, effect="allow").values_list("membership_id", flat=True))
    decided = set(get("access", "BranchPermission").objects.filter(
        permission__slug=REFUND).values_list("membership_id", flat=True))
    decided |= set(get("access", "PermissionOverride").objects.filter(
        permission__slug=REFUND, effect="deny").values_list("membership_id", flat=True))
    members = get("access", "StaffMembership").objects.exclude(status="removed").exclude(pk__in=decided)
    # Those who own the business, and superusers, lose nothing.
    members = members.exclude(user_id=F("tenant__owner__user_id")).exclude(user__is_superuser=True, user__is_active=True)

    places = {}
    rows = get("access", "StaffAssignment").objects.exclude(status="revoked").filter(membership__in=members)
    for row in rows.filter(Q(role_id__in=holding) | Q(membership_id__in=named)).prefetch_related("locations"):
        old = places.get(row.membership_id, set())
        everywhere = old is None or row.all_locations
        places[row.membership_id] = None if everywhere else old | {x.branch_id for x in row.locations.all()}
    # An extra permission without any role: it would count wherever they work later.
    for pk in members.filter(pk__in=named).values_list("pk", flat=True):
        places.setdefault(pk, set())
    return {pk: where for pk, where in places.items() if where is None or where or pk in named}


def take_out(apps, schema_editor):
    on_postgres = schema_editor is not None and schema_editor.connection.vendor == "postgresql"
    if on_postgres:  # nobody is given anything between the question and the answer
        schema_editor.execute("LOCK TABLE role_permission, permission_override, staff_assignment IN SHARE ROW EXCLUSIVE MODE")
    waiting = len(open_places(apps))
    if waiting:
        raise RuntimeError(
            f"{waiting} people can give refunds without a decision by name. Decide about each first: "
            "'manage.py refund_access' lists them, '--allow' / '--refuse' records the decision. Nothing was changed.")
    if on_postgres:
        schema_editor.execute(GUARD)
    get = apps.get_model
    get("access", "RolePermission").objects.filter(permission__slug=REFUND).exclude(role__slug=OWNER).delete()
    for row in get("access", "PermissionOverride").objects.filter(
            permission__slug=REFUND, effect="allow").select_related("membership"):
        get("access", "PermissionAudit").objects.create(
            action="override.removed", tenant_id=row.membership.tenant_id, membership_id=row.membership_id,
            permission_id=row.permission_id, created_at=timezone.now(),
            metadata={"permission_slug": REFUND, "target_user": str(row.membership.user_id),
                      "old_value": {"effect": "allow", "given_by": str(row.created_by_id)},
                      "reason": "now given per branch"})
        row.delete()
    from access.constants.rbac_cache import bust_rbac_catalog_caches

    bust_rbac_catalog_caches()


def stay_out(apps, schema_editor):
    print("\n  WARNING: payments.refund was NOT given back to the cashier or admin role, and the database still refuses it "
          "there. Whoever should give refunds gets the permission by name.", flush=True)


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0023_branch_permission"),
        ("orders", "0019_backfill_payments"),
        ("wallet", "0006_commission_refund_kind"),
    ]
    operations = [migrations.RunPython(take_out, stay_out)]
