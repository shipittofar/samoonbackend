"""Phase 3: each floor plan table has a printed QR code that opens the table's
page, and dine-in orders remember which table they were for."""
from django.core.cache import cache
from django.test import TestCase, override_settings

from floorplans.models import Table
from floorplans.tests.test_floorplans import api, layout, table
from orders.models import Order, OrderType, PaymentMethod
from orders.tests.test_console_websocket import assign_role, make_tenant_with_owner, make_user
from orders.tests.test_orders_runtime import make_branch, make_menu_item
from tenants.models.qr_code import QrCode, QrEntityType


@override_settings(PUBLIC_SITE_URL="https://samoon.test")
class TableCodeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, name="Valiasr", table_ordering_enabled=True)
        self.other = make_branch(self.tenant, name="Tajrish", table_ordering_enabled=True)
        self.base = f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/"

    def save(self, floors, version=0, branch=None):
        res = api(self.owner).put(f"{self.base}{(branch or self.branch).id}/", {"version": version, "floors": floors}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        return res.data

    def codes(self, user=None, branch=None):
        return api(user or self.owner).get(f"{self.base}{(branch or self.branch).id}/qr-codes/")

    def test_every_table_gets_a_lasting_code_that_opens_its_page(self):
        plan = self.save([layout(table("A-1"), table("A-2", seats=2))])
        first = self.codes()
        self.assertEqual(first.status_code, 200)
        self.assertEqual([r["code"] for r in first.data], ["A-1", "A-2"])
        self.assertEqual(first.data[0]["floor_name"], "Ground")
        # Asking again (or after an edit) keeps the printed codes.
        floor = plan["floors"][0]
        floor["tables"][0]["code"] = "B-1"
        self.save([floor], version=1)
        again = self.codes()
        self.assertEqual([r["qr"]["code"] for r in again.data], [r["qr"]["code"] for r in first.data])
        self.assertEqual(QrCode.objects.filter(entity_type=QrEntityType.TABLE, is_active=True).count(), 2)

        row = again.data[0]
        res = self.client.get(f"/qr/{row['qr']['code']}/")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(
            res["Location"],
            f"https://samoon.test/{self.tenant.slug}/{self.branch.slug}/table/{row['table_id']}",
        )

    def test_removed_table_code_stops_and_regenerate_replaces_it(self):
        plan = self.save([layout(table("A-1"), table("A-2"))])
        rows = self.codes().data
        floor = plan["floors"][0]
        floor["tables"] = floor["tables"][:1]
        self.save([floor], version=1)
        self.assertEqual(self.client.get(f"/qr/{rows[1]['qr']['code']}/").status_code, 410)

        url = f"{self.base}{self.branch.id}/tables/{rows[0]['table_id']}/qr-code/regenerate/"
        res = api(self.owner).post(url)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertNotEqual(res.data["qr"]["code"], rows[0]["qr"]["code"])
        self.assertEqual(self.client.get(f"/qr/{rows[0]['qr']['code']}/").status_code, 410)
        self.assertEqual(self.client.get(f"/qr/{res.data['qr']['code']}/").status_code, 302)
        self.assertEqual(self.codes().data[0]["qr"]["code"], res.data["qr"]["code"])
        # Not a table of this branch.
        bad = f"{self.base}{self.other.id}/tables/{rows[0]['table_id']}/qr-code/regenerate/"
        self.assertEqual(api(self.owner).post(bad).data["error"]["code"], "table_not_found")

    def test_staff_see_codes_but_only_managers_make_new_ones(self):
        self.save([layout(table("A-1"))])
        waiter = make_user()
        assign_role(waiter, self.tenant, "waiter", branch=self.branch)
        rows = self.codes(user=waiter)
        self.assertEqual(rows.status_code, 200)
        url = f"{self.base}{self.branch.id}/tables/{rows.data[0]['table_id']}/qr-code/regenerate/"
        self.assertEqual(api(waiter).post(url).status_code, 403)
        self.assertEqual(self.codes(user=make_user()).status_code, 403)

    def test_copied_layout_gets_its_own_codes(self):
        self.save([layout(table("A-1"))])
        mine = self.codes().data
        res = api(self.owner).post(f"{self.base}{self.branch.id}/copy/", {"branch_ids": [str(self.other.id)]}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        theirs = self.codes(branch=self.other).data
        self.assertEqual(theirs[0]["code"], "A-1")
        self.assertNotEqual(theirs[0]["qr"]["code"], mine[0]["qr"]["code"])

    def test_public_table(self):
        plan = self.save([layout(table("A-1", name="By the fountain"))])
        table_id = plan["floors"][0]["tables"][0]["id"]
        res = self.client.get(f"/api/floor-plans/tables/{table_id}/")
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(
            (res.data["code"], res.data["name"], res.data["seats"], res.data["branch_slug"], res.data["tenant_slug"]),
            ("A-1", "By the fountain", 4, self.branch.slug, self.tenant.slug),
        )
        self.assertTrue(res.data["table_ordering_enabled"])
        self.branch.is_active = False
        self.branch.save()
        self.assertEqual(self.client.get(f"/api/floor-plans/tables/{table_id}/").status_code, 400)
        Table.objects.all().delete()
        self.assertEqual(
            self.client.get(f"/api/floor-plans/tables/{table_id}/").data["error"]["code"], "table_not_found"
        )


class OrderTableTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, table_ordering_enabled=True)
        self.other = make_branch(self.tenant, table_ordering_enabled=True)
        self.item = make_menu_item(self.branch)
        res = api(self.owner).put(
            f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{self.branch.id}/",
            {"version": 0, "floors": [layout(table("A-1"), table("7", seats=2))]}, format="json",
        )
        tables = {t["code"]: t["id"] for t in res.data["floors"][0]["tables"]}
        self.a1, self.seven = tables["A-1"], tables["7"]
        self.guest = make_user()

    def order(self, **extra):
        body = {
            "branch_id": str(self.branch.id), "order_type": OrderType.DINE_IN, "payment_method": PaymentMethod.CASH,
            "items": [{"menu_item_id": str(self.item.id), "quantity": 1}], **extra,
        }
        return api(self.guest).post("/api/orders/", body, format="json")

    def test_order_from_a_scanned_table(self):
        res = self.order(table_id=str(self.a1))
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual((res.data["table_code"], str(res.data["table_id"]), res.data["table_number"]), ("A-1", str(self.a1), None))
        # A numeric code also fills the number older screens show.
        res = self.order(table_id=str(self.seven))
        self.assertEqual((res.data["table_code"], res.data["table_number"]), ("7", 7))

    def test_typed_number_links_the_table_with_that_code(self):
        res = self.order(table_number=7)
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual((res.data["table_code"], str(res.data["table_id"])), ("7", str(self.seven)))
        res = self.order(table_number=12)
        self.assertEqual((res.data["table_code"], res.data["table_id"], res.data["table_number"]), ("12", None, 12))

    def test_table_must_be_of_this_branch_and_dine_in_needs_one(self):
        res = self.order(table_id=str(self.a1), branch_id=str(self.other.id), items=[{"menu_item_id": str(make_menu_item(self.other).id), "quantity": 1}])
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.data["error"]["code"], "table_not_found")
        self.assertEqual(self.order().status_code, 400)
        self.assertFalse(Order.objects.filter(branch=self.other).exists())

    def test_order_keeps_its_table_code_when_the_table_goes(self):
        res = self.order(table_id=str(self.a1))
        Table.objects.filter(id=self.a1).delete()
        order = Order.objects.get(pk=res.data["id"])
        self.assertEqual((order.table_code, order.floor_table_id), ("A-1", None))
