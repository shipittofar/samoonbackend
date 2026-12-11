import uuid

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from floorplans.models import Area, Floor, FloorPlan, Table
from floorplans.services.layout import tables_for_party, plan_of
from orders.tests.test_console_websocket import assign_role, make_branch, make_tenant_with_owner, make_user


def api(user=None):
    c = APIClient()
    if user:
        c.force_authenticate(user)
    return c


def table(code, seats=4, **over):
    return {"code": code, "seats": seats, "x": 200, "y": 200, "width": 80, "height": 80, **over}


def layout(*tables, areas=(), fixtures=(), floor_id=None, name="Ground"):
    floor = {"name": name, "width_cm": 1500, "height_cm": 1000, "areas": list(areas), "tables": list(tables),
             "fixtures": list(fixtures)}
    if floor_id:
        floor["id"] = floor_id
    return floor


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.owner, self.tenant = make_tenant_with_owner()
        self.branch = make_branch(self.tenant, name="Valiasr")
        self.other = make_branch(self.tenant, name="Tajrish")
        self.third = make_branch(self.tenant, name="Pasdaran")

    def url(self, branch=None):
        return f"/api/floor-plans/console/tenants/{self.tenant.id}/branches/{(branch or self.branch).id}/"

    def put(self, floors, version=0, user=None, branch=None):
        return api(user or self.owner).put(self.url(branch), {"version": version, "floors": floors}, format="json")

    def saved(self, floors, version=0, branch=None):
        res = self.put(floors, version, branch=branch)
        self.assertEqual(res.status_code, 200, res.content)
        return res.data


class SaveTests(Base):
    def test_empty_branch(self):
        res = api(self.owner).get(self.url())
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.data["version"], res.data["floors"], res.data["can_edit"]), (0, [], True))
        self.assertIn("fixture_kinds", res.data["choices"])
        self.assertEqual(res.data["limits"]["tables"], 500)

    def test_create_then_edit_keeps_ids(self):
        area_id = str(uuid.uuid4())
        first = self.saved([layout(
            table("A-1", area_id=area_id), table("A-2", seats=2, shape="round", tags=["window", "window"]),
            areas=[{"id": area_id, "name": "Terrace", "color": "#22aa66", "x": 300, "y": 300, "width": 600, "height": 400}],
            fixtures=[{"kind": "door", "x": 0, "y": 500, "width": 90, "height": 20, "rotation": 90},
                      {"kind": "wc", "label": "WC", "x": 1400, "y": 900, "width": 200, "height": 200}],
        )])
        self.assertEqual(first["version"], 1)
        floor = first["floors"][0]
        a1, a2 = floor["tables"]
        self.assertEqual((a1["area_id"], a1["max_party"], a2["tags"]), (uuid.UUID(area_id), 4, ["window"]))
        self.assertEqual([f["kind"] for f in floor["fixtures"]], ["door", "wc"])

        # Rename A-1, drop A-2 and the toilet, add a table.
        floor["tables"] = [{**a1, "code": "B-1", "seats": 6}, table("B-2")]
        floor["fixtures"] = floor["fixtures"][:1]
        second = self.saved([floor], version=1)
        self.assertEqual(second["version"], 2)
        codes = {t["code"]: t["id"] for t in second["floors"][0]["tables"]}
        self.assertEqual(codes["B-1"], a1["id"])
        self.assertEqual(set(codes), {"B-1", "B-2"})
        self.assertFalse(Table.objects.filter(id=a2["id"]).exists())
        self.assertEqual(second["floors"][0]["fixtures"][0]["id"], floor["fixtures"][0]["id"])

    def test_someone_saved_meanwhile(self):
        self.saved([layout(table("A-1"))])
        res = self.put([layout(table("A-1"))], version=0)
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data["error"]["code"], "floor_plan_version_conflict")
        self.assertEqual(FloorPlan.objects.get(branch=self.branch).version, 1)

    def test_codes_can_swap(self):
        floor = self.saved([layout(table("A-1"), table("A-2"))])["floors"][0]
        t1, t2 = floor["tables"]
        floor["tables"] = [{**t1, "code": "A-2"}, {**t2, "code": "A-1"}]
        got = {t["id"]: t["code"] for t in self.saved([floor], version=1)["floors"][0]["tables"]}
        self.assertEqual((got[t1["id"]], got[t2["id"]]), ("A-2", "A-1"))

    def test_table_moves_to_a_new_floor_while_the_old_one_goes(self):
        floor = self.saved([layout(table("A-1"))])["floors"][0]
        moved = floor["tables"][0]
        upstairs = layout({**moved}, name="First")
        upstairs["level"] = 1
        got = self.saved([upstairs], version=1)["floors"][0]
        self.assertEqual(got["tables"][0]["id"], moved["id"])
        self.assertFalse(Floor.objects.filter(id=floor["id"]).exists())

    def test_refused_layouts(self):
        other_floor_area = str(uuid.uuid4())
        bad = [
            [layout(table("A-1"), table("a-1"))],  # same code, any case
            [layout(table("A 1"))],  # space in a code
            [layout(table("~1"))],
            [layout(table("A-1", min_party=5, max_party=3))],
            [layout(table("S-1", seats=2, kind="seat"))],
            [layout(table("A-1", x=1600))],  # outside the floor
            [layout(table("A-1", area_id=other_floor_area)),
             layout(areas=[{"id": other_floor_area, "name": "Up", "x": 1, "y": 1, "width": 10, "height": 10}])],
            [layout(table("A-1", tags=["jacuzzi"]))],
            [layout(fixtures=[{"kind": "pool", "x": 1, "y": 1, "width": 10, "height": 10}])],
            [{"name": "Tiny", "width_cm": 50, "height_cm": 1000}],
            [layout() for _ in range(21)],
        ]
        for floors in bad:
            self.assertEqual(self.put(floors).status_code, 400, floors)
        self.assertFalse(FloorPlan.objects.filter(branch=self.branch, version__gt=0).exists())

    def test_ids_of_another_branch_are_refused(self):
        theirs = self.saved([layout(table("A-1"))], branch=self.other)["floors"][0]["tables"][0]
        res = self.put([layout(table("A-1", id=str(theirs["id"])))])
        self.assertEqual(res.status_code, 400)
        self.assertEqual(Table.objects.get(id=theirs["id"]).plan.branch, self.other)

    def test_clearing_the_layout(self):
        self.saved([layout(table("A-1"))])
        self.assertEqual(self.saved([], version=1)["floors"], [])
        self.assertEqual(Table.objects.count(), 0)


class PermissionTests(Base):
    def test_who_sees_and_who_changes(self):
        waiter, admin, outsider = make_user(), make_user(), make_tenant_with_owner()[0]
        assign_role(waiter, self.tenant, "waiter", branch=self.branch)
        assign_role(admin, self.tenant, "admin", branch=self.branch)
        got = api(waiter).get(self.url())
        self.assertEqual((got.status_code, got.data["can_edit"]), (200, False))
        self.assertEqual(self.put([layout(table("A-1"))], user=waiter).status_code, 403)
        self.assertEqual(self.put([layout(table("A-1"))], user=admin).status_code, 200)
        self.assertEqual(api(outsider).get(self.url()).status_code, 403)
        self.assertEqual(api().get(self.url()).status_code, 401)
        # The waiter's branch only, in the branch list.
        rows = api(waiter).get(f"/api/floor-plans/console/tenants/{self.tenant.id}/").data
        self.assertEqual([r["branch_name"] for r in rows], ["Valiasr"])
        self.assertTrue(rows[0]["has_plan"])
        self.assertEqual((rows[0]["tables"], rows[0]["seats"]), (1, 4))


class CopyTests(Base):
    def copy(self, *branches, replace=False, user=None, source=None):
        return api(user or self.owner).post(
            self.url(source) + "copy/", {"branch_ids": [str(b.id) for b in branches], "replace": replace}, format="json"
        )

    def test_copy_to_branches(self):
        area_id = str(uuid.uuid4())
        self.saved([layout(
            table("A-1", area_id=area_id), table("A-2"),
            areas=[{"id": area_id, "name": "Hall", "x": 500, "y": 500, "width": 900, "height": 900}],
            fixtures=[{"kind": "window", "x": 700, "y": 0, "width": 200, "height": 10}],
        )])
        res = self.copy(self.other, self.third, self.branch)  # the source itself is skipped
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(len(res.data["copied"]), 2)
        mine = plan_of(self.branch)
        theirs = plan_of(self.other)
        self.assertEqual(theirs.copied_from, self.branch)
        their_tables = list(theirs.tables.order_by("code"))
        self.assertEqual([t.code for t in their_tables], ["A-1", "A-2"])
        self.assertFalse({t.id for t in their_tables} & set(mine.tables.values_list("id", flat=True)))
        self.assertEqual(their_tables[0].area.floor.plan, theirs)
        self.assertEqual(their_tables[0].area.name, "Hall")
        self.assertEqual(Area.objects.filter(floor__plan=theirs).count(), 1)
        # The copy is its own: editing it leaves the source alone.
        floor = self.saved([layout(table("Z-9"))], version=1, branch=self.other)
        self.assertEqual(floor["version"], 2)
        self.assertEqual(sorted(mine.tables.values_list("code", flat=True)), ["A-1", "A-2"])

    def test_existing_layout_needs_replace(self):
        self.saved([layout(table("A-1"))])
        self.saved([layout(table("T-1"))], branch=self.other)
        res = self.copy(self.other, self.third)
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.data["error"]["diagnostics"]["branch_ids"], [str(self.other.id)])
        self.assertFalse(FloorPlan.objects.filter(branch=self.third).exists())  # all or none
        self.assertEqual(self.copy(self.other, self.third, replace=True).status_code, 200)
        self.assertEqual(list(plan_of(self.other).tables.values_list("code", flat=True)), ["A-1"])
        self.assertEqual(plan_of(self.other).version, 2)

    def test_nothing_to_copy(self):
        self.assertEqual(self.copy(self.other).status_code, 400)

    def test_only_own_branches_with_rights(self):
        self.saved([layout(table("A-1"))])
        _, other_tenant = make_tenant_with_owner()
        foreign = make_branch(other_tenant)
        res = self.copy(foreign)
        self.assertEqual((res.status_code, res.data["error"]["code"]), (400, "branch_not_found"))
        self.assertFalse(FloorPlan.objects.filter(branch=foreign).exists())
        admin = make_user()
        assign_role(admin, self.tenant, "admin", branch=self.branch)
        self.assertEqual(self.copy(self.other, user=admin).status_code, 403)


class PublicTests(Base):
    def setUp(self):
        super().setUp()
        self.saved([layout(
            table("T2", seats=2), table("T4", seats=4), table("T6", seats=6, min_party=3),
            table("T4x", seats=4, max_party=5), table("VIP", seats=8, bookable=False),
            table("B1", seats=1, kind="seat", shape="round"),
        )])

    def public(self, branch=None, **params):
        return api().get(f"/api/floor-plans/branches/{(branch or self.branch).id}/", params)

    def codes(self, ids):
        names = dict(Table.objects.values_list("id", "code"))
        return [names[i] for i in ids]

    def test_suggestions_for_the_party(self):
        res = self.public(guests=4)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.codes(res.data["suggested_table_ids"]), ["T4", "T4x", "T6"])
        fits = {t["code"]: t["fits"] for t in res.data["floors"][0]["tables"]}
        self.assertEqual(fits, {"T2": False, "T4": True, "T6": True, "T4x": True, "VIP": False, "B1": False})
        # Five only fit with an extra chair, after the tables with enough seats.
        self.assertEqual(self.codes(self.public(guests=5).data["suggested_table_ids"]), ["T6", "T4x"])
        self.assertEqual(self.codes(self.public(guests=1).data["suggested_table_ids"]), ["B1", "T2", "T4", "T4x"])
        self.assertNotIn("copied_from", res.data)

    def test_without_guests_and_closed_branches(self):
        self.assertNotIn("suggested_table_ids", self.public().data)
        self.assertEqual(self.public(guests=0).status_code, 400)
        self.branch.reservations_enabled = False
        self.branch.save()
        self.assertEqual(self.public().data["error"]["code"], "reservations_disabled")
        self.branch.is_active = False
        self.branch.save()
        self.assertEqual(self.public().data["error"]["code"], "branch_not_found")

    def test_helper_on_an_empty_branch(self):
        self.assertEqual(tables_for_party(plan_of(self.other), 2), [])
        self.assertEqual(self.public(branch=self.other).data["floors"], [])
