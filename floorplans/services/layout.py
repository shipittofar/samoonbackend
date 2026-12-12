"""Reading, saving and copying a branch's floor plan, and fitting a party to
its tables. See floorplans.models for the shape of a layout."""
from __future__ import annotations

import uuid
from collections.abc import Iterable

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from core.exceptions import FloorPlanEmptyException, FloorPlanExistsException, FloorPlanVersionConflictException
from floorplans.models import Area, Fixture, Floor, FloorPlan, Table
from reservations.models import Reservation
from reservations.services.tables import reseat
from tenants.models import Branch
from uploads.services.attach import attach_asset_to_instance, detach_asset

from .tables import retire_table_codes

BACKGROUND_PURPOSE = "floor_plan_background"

# Sizes are centimetres.
LIMITS = {
    "floors": 20,
    "areas_per_floor": 50,
    "tables": 500,
    "fixtures_per_floor": 500,
    "floor_size": (100, 50_000),
    "shape_size": (10, 50_000),
    "level": (-10, 200),
    "seats": (1, 50),
    "party": (1, 100),
}

FLOOR_FIELDS = ("name", "level", "width_cm", "height_cm", "sort_order")
AREA_FIELDS = ("floor_id", "name", "color", "x", "y", "width", "height", "sort_order")
SHAPE_FIELDS = ("x", "y", "width", "height", "rotation", "sort_order")
TABLE_FIELDS = (
    "floor_id", "area_id", "kind", "shape", "code", "name", "seats", "min_party", "max_party", "bookable", "tags",
    *SHAPE_FIELDS,
)
FIXTURE_FIELDS = ("floor_id", "kind", "label", *SHAPE_FIELDS)


# ── Reading ──────────────────────────────────────────────────────────────────


def plan_of(branch) -> FloorPlan | None:
    return (
        FloorPlan.objects.filter(branch=branch)
        .prefetch_related("floors__areas", "floors__tables", "floors__fixtures")
        .first()
    )


def _shape(row) -> dict:
    return {f: getattr(row, f) for f in ("x", "y", "width", "height", "rotation")}


def background_of(floor: Floor) -> dict | None:
    """A floor's picture and where it lies, or None."""
    if not floor.background:
        return None
    try:
        url = floor.background.url
    except (ValueError, AttributeError):
        return None
    return {
        "asset_id": floor.background_asset_id,
        "url": url,
        "x": floor.background_x,
        "y": floor.background_y,
        "width": floor.background_width or floor.width_cm,
        "height": floor.background_height or floor.height_cm,
        "opacity": floor.background_opacity,
        "public": floor.background_public,
    }


def public_backgrounds(out: dict) -> dict:
    """A serialized layout as guests see it: only the pictures shown to them."""
    for floor in out["floors"]:
        bg = floor.get("background")
        floor["background"] = (
            {k: v for k, v in bg.items() if k != "asset_id"} if bg and bg["public"] else None
        )
    return out


def serialize(plan: FloorPlan | None) -> dict:
    """The whole layout as the console edits it; an empty one without a plan."""
    if plan is None:
        return {"version": 0, "updated_at": None, "copied_from": None, "floors": []}
    return {
        "version": plan.version,
        "updated_at": plan.updated_at,
        "copied_from": plan.copied_from_id,
        "floors": [
            {
                "id": floor.id,
                "name": floor.name,
                "level": floor.level,
                "width_cm": floor.width_cm,
                "height_cm": floor.height_cm,
                "background": background_of(floor),
                "areas": [
                    {"id": a.id, "name": a.name, "color": a.color, "x": a.x, "y": a.y, "width": a.width, "height": a.height}
                    for a in floor.areas.all()
                ],
                "tables": [
                    {
                        "id": t.id, "area_id": t.area_id, "kind": t.kind, "shape": t.shape, "code": t.code,
                        "name": t.name, "seats": t.seats, "min_party": t.min_party, "max_party": t.max_party,
                        "bookable": t.bookable, "tags": list(t.tags), **_shape(t),
                    }
                    for t in floor.tables.all()
                ],
                "fixtures": [
                    {"id": f.id, "kind": f.kind, "label": f.label, **_shape(f)} for f in floor.fixtures.all()
                ],
            }
            for floor in plan.floors.all()
        ],
    }


def summary(plan: FloorPlan | None) -> dict:
    """Counts for a list of branches (e.g. choosing where to copy a layout)."""
    if plan is None:
        return {"has_plan": False, "version": 0, "floors": 0, "tables": 0, "seats": 0, "updated_at": None}
    tables = list(plan.tables.values_list("seats", flat=True))
    return {
        "has_plan": plan.floors.exists(),
        "version": plan.version,
        "floors": plan.floors.count(),
        "tables": len(tables),
        "seats": sum(tables),
        "updated_at": plan.updated_at,
    }


# ── Fitting a party ──────────────────────────────────────────────────────────


def tables_for_party(plan: FloorPlan | None, party_size: int) -> list[Table]:
    """Bookable tables offered for ``party_size``, best first: the fewest empty
    chairs, then the plan's own order. Whether they are free at a time is the
    reservation's business, not the layout's."""
    if plan is None:
        return []
    rows = [
        t for floor in plan.floors.all() for t in floor.tables.all()
        if t.bookable and t.min_party <= party_size <= t.max_party
    ]
    floor_order = {floor.id: i for i, floor in enumerate(plan.floors.all())}
    return sorted(rows, key=lambda t: (t.seats < party_size, abs(t.seats - party_size), floor_order[t.floor_id], t.sort_order))


# ── Saving ───────────────────────────────────────────────────────────────────


def _check(floors: list[dict]) -> None:
    """What a single field can't see: ids, codes, references, bounds."""
    errors: dict[str, str] = {}
    if len(floors) > LIMITS["floors"]:
        errors["floors"] = f"At most {LIMITS['floors']} floors."
    seen_ids: set = set()
    codes: dict[str, str] = {}
    table_count = 0
    for i, floor in enumerate(floors):
        where = f"floors[{i}]"
        width, height = floor["width_cm"], floor["height_cm"]
        area_ids = set()
        for kind in ("areas", "tables", "fixtures"):
            for j, row in enumerate(floor.get(kind, [])):
                if row["id"] in seen_ids:
                    errors[f"{where}.{kind}[{j}].id"] = "Used twice."
                seen_ids.add(row["id"])
                if not (row["x"] <= width and row["y"] <= height):
                    errors[f"{where}.{kind}[{j}]"] = "Outside the floor."
                if kind == "areas":
                    area_ids.add(row["id"])
        if floor["id"] in seen_ids:
            errors[f"{where}.id"] = "Used twice."
        seen_ids.add(floor["id"])
        if len(floor.get("areas", [])) > LIMITS["areas_per_floor"]:
            errors[f"{where}.areas"] = f"At most {LIMITS['areas_per_floor']} areas on a floor."
        if len(floor.get("fixtures", [])) > LIMITS["fixtures_per_floor"]:
            errors[f"{where}.fixtures"] = f"At most {LIMITS['fixtures_per_floor']} items on a floor."
        for j, table in enumerate(floor.get("tables", [])):
            table_count += 1
            key = table["code"].casefold()
            if key in codes:
                errors[f"{where}.tables[{j}].code"] = f"Code {table['code']} is used twice."
            codes[key] = table["code"]
            if table.get("area_id") and table["area_id"] not in area_ids:
                errors[f"{where}.tables[{j}].area_id"] = "Not an area of this floor."
            if table["min_party"] > table["max_party"]:
                errors[f"{where}.tables[{j}].min_party"] = "Larger than the most guests."
    if table_count > LIMITS["tables"]:
        errors["tables"] = f"At most {LIMITS['tables']} tables and seats."
    if errors:
        raise ValidationError(errors)


def _rows(floors: list[dict]):
    """Flat {id: fields} per kind, with each row's floor and its order."""
    out = {"floors": {}, "areas": {}, "tables": {}, "fixtures": {}}
    for i, floor in enumerate(floors):
        out["floors"][floor["id"]] = {**{f: floor[f] for f in FLOOR_FIELDS if f in floor}, "sort_order": i}
        for kind in ("areas", "tables", "fixtures"):
            for j, row in enumerate(floor.get(kind, [])):
                out[kind][row["id"]] = {**row, "floor_id": floor["id"], "sort_order": j}
    return out


def _foreign(model, lookup: str, plan: FloorPlan, ids: Iterable) -> bool:
    return model.objects.filter(id__in=list(ids)).exclude(**{lookup: plan}).exists()


def _upsert(model, plan_filter: dict, rows: dict, fields: tuple, extra: dict | None = None) -> None:
    existing = {obj.id: obj for obj in model.objects.filter(id__in=list(rows), **plan_filter)}
    new, changed = [], []
    for row_id, data in rows.items():
        values = {f: data.get(f) for f in fields if f in data}
        values.update(extra or {})
        obj = existing.get(row_id)
        if obj is None:
            new.append(model(id=row_id, **values))
        else:
            for f, v in values.items():
                setattr(obj, f, v)
            changed.append(obj)
    if changed:
        model.objects.bulk_update(changed, [f for f in (*fields, *(extra or {})) if f != "id"])
    if new:
        model.objects.bulk_create(new)


def save_layout(branch, floors: list[dict], *, version: int, actor=None, copied_from=None) -> FloorPlan:
    """Replace the branch's layout with ``floors`` (validated input with ids).
    Rows keep their ids; rows left out are removed. ``version`` must be the one
    the edit started from."""
    for floor in floors:
        floor.setdefault("id", uuid.uuid4())
        for kind in ("areas", "tables", "fixtures"):
            for row in floor.setdefault(kind, []):
                row.setdefault("id", uuid.uuid4())
    _check(floors)
    rows = _rows(floors)
    with transaction.atomic():
        Branch.objects.select_for_update().filter(pk=branch.pk).values_list("pk").first()
        plan, _ = FloorPlan.objects.get_or_create(branch=branch)
        if version != plan.version:
            raise FloorPlanVersionConflictException()
        if (
            _foreign(Floor, "plan", plan, rows["floors"])
            or _foreign(Area, "floor__plan", plan, rows["areas"])
            or _foreign(Table, "plan", plan, rows["tables"])
            or _foreign(Fixture, "floor__plan", plan, rows["fixtures"])
        ):
            raise ValidationError({"floors": "An id belongs to another floor plan."})

        # Removed tables go first, so their codes are free for the rest; their
        # printed QR codes stop working.
        removed = Table.objects.filter(plan=plan).exclude(id__in=list(rows["tables"]))
        retire_table_codes(removed.values_list("id", flat=True))
        # Reservations still to come lose these tables; they are seated again
        # once the new layout is written.
        unseated = set(_upcoming_at(removed))
        removed.delete()
        # Codes may swap between tables (A-1 <-> A-2): park the kept ones on a
        # unique stand-in so the unique code never trips halfway.
        kept = list(Table.objects.filter(plan=plan, id__in=list(rows["tables"])))
        for table in kept:
            table.code = "~" + table.id.hex[:15]
        Table.objects.bulk_update(kept, ["code"])

        # Write before removing floors and areas: a table moved off a floor
        # that goes away must not be deleted with it.
        _upsert(Floor, {"plan": plan}, rows["floors"], FLOOR_FIELDS, {"plan": plan})
        _upsert(Area, {"floor__plan": plan}, rows["areas"], AREA_FIELDS)
        _upsert(Table, {"plan": plan}, rows["tables"], TABLE_FIELDS, {"plan": plan})
        _upsert(Fixture, {"floor__plan": plan}, rows["fixtures"], FIXTURE_FIELDS)

        Fixture.objects.filter(floor__plan=plan).exclude(id__in=list(rows["fixtures"])).delete()
        Area.objects.filter(floor__plan=plan).exclude(id__in=list(rows["areas"])).delete()
        gone = Floor.objects.filter(plan=plan).exclude(id__in=list(rows["floors"]))
        for floor in gone.filter(background_asset__isnull=False).select_related("background_asset"):
            detach_asset(floor.background_asset)
        gone.delete()
        for floor in floors:
            if "background" in floor:
                _set_background(Floor.objects.get(pk=floor["id"]), floor["background"], branch=branch, actor=actor)

        plan.version += 1
        plan.updated_by = actor
        if copied_from is not None:
            plan.copied_from = copied_from
        plan.save()
        if unseated:
            reseat(unseated)
    return plan_of(branch)


def _set_background(floor: Floor, value: dict | None, *, branch, actor) -> None:
    """Give a floor its picture (an upload of this branch's business), move
    it, or take it away; the previous upload is let go."""
    if value is None:
        if floor.background_asset_id or floor.background:
            attach_asset_to_instance(
                instance=floor, image_field="background", asset_fk="background_asset", asset=None,
                user=actor, purpose=BACKGROUND_PURPOSE,
            )
            floor.save(update_fields=["background", "background_asset"])
        return
    if value["asset_id"] != floor.background_asset_id:
        if actor is None:
            raise ValidationError({"floors": "A picture can only be set by a person."})
        attach_asset_to_instance(
            instance=floor, image_field="background", asset_fk="background_asset", asset=value["asset_id"],
            user=actor, purpose=BACKGROUND_PURPOSE, tenant_id=branch.tenant_id, branch_id=branch.id,
            attached_to_type="floor_plan_floor",
        )
    floor.background_x, floor.background_y = value["x"], value["y"]
    floor.background_width, floor.background_height = value["width"], value["height"]
    floor.background_opacity = value.get("opacity", 40)
    floor.background_public = value.get("public", False)
    floor.save(update_fields=[
        "background", "background_asset", "background_x", "background_y", "background_width",
        "background_height", "background_opacity", "background_public",
    ])


def _upcoming_at(tables) -> list:
    """Active reservations, not yet over, that hold any of these tables."""
    from reservations.services.slots import ACTIVE_STATUSES

    return list(
        Reservation.tables.through.objects.filter(
            table__in=tables,
            reservation__status__in=ACTIVE_STATUSES,
            reservation__ends_at__gt=timezone.now(),
        ).values_list("reservation_id", flat=True)
    )


# ── Copying ──────────────────────────────────────────────────────────────────


def _fresh_ids(floors: list[dict]) -> list[dict]:
    """The same layout with new ids (an id belongs to one plan), references kept."""
    out = []
    for floor in floors:
        area_ids = {a["id"]: uuid.uuid4() for a in floor["areas"]}
        out.append({
            # A floor's picture stays with its branch (an upload belongs to one place).
            **{k: v for k, v in floor.items() if k not in ("areas", "tables", "fixtures", "background")},
            "id": uuid.uuid4(),
            "areas": [{**a, "id": area_ids[a["id"]]} for a in floor["areas"]],
            "tables": [
                {**t, "id": uuid.uuid4(), "area_id": area_ids.get(t["area_id"]) if t["area_id"] else None}
                for t in floor["tables"]
            ],
            "fixtures": [{**f, "id": uuid.uuid4()} for f in floor["fixtures"]],
        })
    return out


def copy_layout(*, source: Branch, targets: list[Branch], replace: bool, actor=None) -> list[FloorPlan]:
    """Give each target branch a copy of the source's layout, all or none.
    A target that already has a layout is only replaced with ``replace``."""
    floors = serialize(plan_of(source))["floors"]
    if not floors:
        raise FloorPlanEmptyException()
    targets = sorted({t.pk: t for t in targets if t.pk != source.pk}.values(), key=lambda b: str(b.pk))
    with transaction.atomic():
        list(Branch.objects.select_for_update().filter(pk__in=[t.pk for t in targets]).values_list("pk"))
        taken = [
            t.pk for t in targets
            if Floor.objects.filter(plan__branch=t).exists()
        ]
        if taken and not replace:
            raise FloorPlanExistsException(taken)
        plans = []
        for target in targets:
            current = FloorPlan.objects.filter(branch=target).values_list("version", flat=True).first() or 0
            plans.append(save_layout(target, _fresh_ids(floors), version=current, actor=actor, copied_from=source))
    return plans
