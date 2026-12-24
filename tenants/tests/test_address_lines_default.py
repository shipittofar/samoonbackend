"""``branch.address_lines`` while an older version of the code is still running."""
import uuid

from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase

from tenants.models import Branch
from tenants.services.branch_address import display_address
from tenants.tests.test_branch_create import make_tenant_with_owner


class AddressLinesDefaultTests(TestCase):
    def test_a_branch_added_without_naming_the_column(self):
        """What 3919de0 does: its INSERT does not know the column."""
        _, tenant = make_tenant_with_owner()
        known = Branch.objects.create(tenant=tenant, name="North", address="خیابان ولیعصر")
        names = [f.column for f in Branch._meta.local_concrete_fields if f.column != "address_lines"]
        quoted = [connection.ops.quote_name(n) for n in names]
        new = uuid.uuid4()
        own = {"id": Branch._meta.pk.get_db_prep_value(new, connection), "slug": "south", "name": "South"}
        values = ["%s" if n in own else q for n, q in zip(names, quoted)]
        with connection.cursor() as c:
            c.execute(
                f"INSERT INTO branch ({', '.join(quoted)}) SELECT {', '.join(values)} FROM branch WHERE id = %s",
                [own[n] for n in names if n in own] + [Branch._meta.pk.get_db_prep_value(known.pk, connection)])
        added = Branch.objects.get(pk=new)
        self.assertEqual(added.address_lines, {})
        # The owner's own words until the other language is looked up.
        self.assertIn("ولیعصر", display_address(added, "fa"))
        added.address = "خیابان انقلاب"
        added.save()
        self.assertIn("انقلاب", display_address(Branch.objects.get(pk=new), "fa"))

    def test_python_and_the_database_give_the_same(self):
        _, tenant = make_tenant_with_owner()
        branch = Branch(tenant=tenant, name="North")
        self.assertEqual(branch.address_lines, {})
        branch.address_lines["fa"] = "x"
        self.assertEqual(Branch(tenant=tenant, name="South").address_lines, {})  # not shared

    def test_the_step_before_the_refund_decisions_brings_it(self):
        plan = MigrationLoader(None).graph.forwards_plan(("access", "0023_branch_permission"))
        self.assertIn(("tenants", "0039_address_lines_db_default"), plan)
