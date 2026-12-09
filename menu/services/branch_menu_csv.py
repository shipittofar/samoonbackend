"""A branch's own menu ⇄ CSV: bulk import, export and an example template.

Same two-step flow as the library CSV (``catalog_csv``): ``check`` (dry run)
reports every row as create / update / skip / error, then ``import`` applies
it. A file with any error is refused as a whole, so nothing is half-imported.

Kinds: ``items``, ``categories``, ``tags``. An items file creates the
categories and tags it names when the branch does not have them yet. Names
match without regard to case; an item is the same item when its category and
name match.

When a row updates an existing entry (``on_existing=update``), only the
cells that are filled in change; an empty cell keeps the current value. So a
file with just ``category,name,price`` updates prices and nothing else.
"""
from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.db.models import Max
from rest_framework.exceptions import ValidationError

from menu.models import MenuCategory, MenuItem, Tag
from menu.selectors.category_dal import CategoryDataAccessLayer
from menu.selectors.item_dal import ItemDataAccessLayer
from menu.selectors.tag_dal import TagDataAccessLayer
from menu.services.catalog_csv import (
    FALSE,
    HEX_COLOR,
    LIST_SEPARATOR,
    MAX_PRICE,
    MAX_ROWS,
    TRUE,
    Row,
    _decode,
    _header,
    _list,
    _number,
    _reader,
    _text,
    _write_columns,
)

COLUMNS = {
    "categories": ["name", "description", "sort_order"],
    "tags": ["name", "description", "icon", "color", "is_active", "display_order"],
    "items": ["category", "name", "description", "price", "discount", "preparation_time", "calories",
              "is_active", "available", "is_featured", "tags"],
}
REQUIRED = {"categories": ["name"], "tags": ["name"], "items": ["category", "name"]}
NAME_LIMIT = {"categories": 255, "tags": 50, "items": 255}
MAX_DISCOUNT = Decimal("1000")  # max_digits=5, decimal_places=2

EXAMPLES = {
    "categories": [
        {"name": "نوشیدنی گرم", "description": "قهوه و چای", "sort_order": "1"},
        {"name": "دسر", "sort_order": "2"},
    ],
    "tags": [
        {"name": "گیاهی", "icon": "🌱", "color": "#2ecc71"},
        {"name": "تند", "icon": "🌶", "color": "#e74c3c"},
    ],
    "items": [
        {"category": "نوشیدنی گرم", "name": "لاته", "description": "اسپرسو و شیر", "price": "120000",
         "preparation_time": "5", "tags": "گیاهی"},
        {"category": "دسر", "name": "چیزکیک", "price": "150000", "calories": "420", "available": "1"},
    ],
}


def _kind(kind: str) -> str:
    if kind not in COLUMNS:
        raise ValidationError({"kind": "CSV works for items, categories and tags."})
    return kind


def _flag(row: Row, key: str) -> bool | None:
    """1 / 0 (or yes / no in fa, en, ar); None when the cell is empty."""
    value = (row.values.get(key) or "").strip().lower()
    if not value:
        return None
    if value in TRUE:
        return True
    if value in FALSE:
        return False
    row.errors.append(f"{key}: use 1 or 0.")
    return None


def _filled(data: dict) -> dict:
    return {k: v for k, v in data.items() if v is not None and v != ""}


def _by_name(rows) -> dict:
    out: dict = {}
    for row in rows:
        out.setdefault(row.name.strip().lower(), row)
    return out


# ── check ────────────────────────────────────────────────────────────────────

def check(*, branch, kind: str, raw: bytes, on_existing: str = "skip") -> dict:
    """Read and validate the file against this branch's menu; nothing is written."""
    kind = _kind(kind)
    if on_existing not in ("skip", "update"):
        raise ValidationError({"on_existing": "Use skip or update."})
    reader = _reader(_decode(raw))
    headers = [_header(h) for h in (reader.fieldnames or [])]
    missing = [c for c in REQUIRED[kind] if c not in headers]
    if missing:
        raise ValidationError({"file": f"Missing column(s): {', '.join(missing)}. Download the template to see the columns."})
    unknown = [h for h in headers if h and h not in COLUMNS[kind]]

    categories = _by_name(MenuCategory.objects.filter(branch=branch))
    tags = _by_name(Tag.objects.filter(branch=branch))
    items: dict = {}
    if kind == "items":
        for item in MenuItem.objects.filter(branch=branch):
            items.setdefault((item.category_id, item.name.strip().lower()), item)

    rows: list[Row] = []
    seen: dict = {}
    new_categories: dict[str, str] = {}
    new_tags: dict[str, str] = {}
    for line, raw_row in enumerate(reader, start=2):
        if line - 1 > MAX_ROWS:
            raise ValidationError({"file": f"At most {MAX_ROWS} rows per file."})
        values = {_header(k): (v or "") for k, v in raw_row.items() if k is not None}
        if not any(str(v).strip() for v in values.values()):
            continue
        row = Row(line=line, values=values)
        row.name = _text(row, "name", NAME_LIMIT[kind])
        if not row.name:
            row.errors.append("name is required.")
        data = {"description": _text(row, "description", 2000)}

        if kind == "categories":
            data["sort_order"] = _number(row, "sort_order", high=2**31)
            existing = categories.get(row.name.lower())
            dup_key = row.name.lower()
        elif kind == "tags":
            color = _text(row, "color", 7)
            if color and not HEX_COLOR.match(color):
                row.errors.append("color: use a value like #2ecc71.")
            data.update(
                icon=_text(row, "icon", 16), color=color, is_active=_flag(row, "is_active"),
                display_order=_number(row, "display_order", high=2**31),
            )
            existing = tags.get(row.name.lower())
            dup_key = row.name.lower()
        else:
            category_name = _text(row, "category")
            if not category_name:
                row.errors.append("category is required.")
            category = categories.get(category_name.lower()) if category_name else None
            if category is None and category_name:
                new_categories.setdefault(category_name.lower(), category_name)
                row.notes.append(f"new category \"{category_name}\"")
            data.update(
                category=category, category_name=category_name,
                price=_number(row, "price", decimal=True, high=MAX_PRICE),
                discount=_number(row, "discount", decimal=True, high=MAX_DISCOUNT),
                preparation_time=_number(row, "preparation_time", high=100000),
                calories=_number(row, "calories", high=100000),
                is_active=_flag(row, "is_active"), available=_flag(row, "available"),
                is_featured=_flag(row, "is_featured"), tags=[],
            )
            for tag_name in _list(row, "tags"):
                if len(tag_name) > NAME_LIMIT["tags"]:
                    row.errors.append(f"tags: \"{tag_name}\" is too long (max {NAME_LIMIT['tags']}).")
                    continue
                tag = tags.get(tag_name.lower())
                if tag is None:
                    new_tags.setdefault(tag_name.lower(), tag_name)
                    row.notes.append(f"new tag \"{tag_name}\"")
                data["tags"].append(tag or tag_name)
            existing = items.get((category.id, row.name.lower())) if category is not None else None
            dup_key = (category_name.lower(), row.name.lower())
            if existing is None and data["price"] is None and row.name:
                row.errors.append("price is required for a new item.")

        if row.name and dup_key in seen:
            row.errors.append(f"appears twice in this file (also on row {seen[dup_key]}).")
        elif row.name:
            seen[dup_key] = line
        row.existing = existing
        row.data = data
        if row.errors:
            row.action = "error"
        elif existing is not None:
            row.action = "update" if on_existing == "update" else "skip"
        rows.append(row)

    if not rows:
        raise ValidationError({"file": "The file has no rows."})
    summary = {a: sum(1 for r in rows if r.action == a) for a in ("create", "update", "skip", "error")}
    summary.update(new_categories=len(new_categories), new_tags=len(new_tags))
    return {
        "kind": kind,
        "summary": summary,
        "unknown_columns": unknown,
        "rows": [
            {"line": r.line, "name": r.name, "action": r.action, "errors": r.errors, "notes": r.notes}
            for r in rows
        ],
        "_branch_id": branch.id,
        "_rows": rows,
        "_new_categories": new_categories,
        "_new_tags": new_tags,
    }


def public(report: dict) -> dict:
    return {k: v for k, v in report.items() if not k.startswith("_")}


# ── import ───────────────────────────────────────────────────────────────────

class _Writer:
    def __init__(self, branch_id):
        self.branch_id = branch_id
        self.categories: dict[str, MenuCategory] = {}
        self.tags: dict[str, Tag] = {}
        self.touched_items: set = set()
        self.touched_categories: set = set()
        self.touched_tags: set = set()

    def _next_sort_order(self) -> int:
        last = MenuCategory.objects.filter(branch_id=self.branch_id).aggregate(m=Max("sort_order"))["m"]
        return (last or 0) + 1

    def new_category(self, name: str, description: str = "", sort_order=None) -> MenuCategory:
        category = CategoryDataAccessLayer.create_category(
            branch_id=self.branch_id, name=name, description=description,
            sort_order=sort_order if sort_order is not None else self._next_sort_order(),
        )
        self.categories[name.lower()] = category
        return category

    def new_tag(self, name: str, **fields) -> Tag:
        tag = TagDataAccessLayer.create_tag(self.branch_id, name, **_filled(fields))
        self.tags[name.lower()] = tag
        return tag

    def tag_ids(self, tags: list) -> list[int]:
        return list(dict.fromkeys(t.id if isinstance(t, Tag) else self.tags[t.lower()].id for t in tags))

    def refresh_caches(self):
        branch_id = self.branch_id
        items, categories, tags = set(self.touched_items), set(self.touched_categories), set(self.touched_tags)

        def run():
            for category_id, item_id in items:
                ItemDataAccessLayer.invalidate_item_cache(branch_id, category_id, item_id)
            for category_id in categories:
                CategoryDataAccessLayer.invalidate_category_cache(branch_id, category_id)
            for tag_id in tags:
                TagDataAccessLayer.invalidate_tag_cache(branch_id, tag_id)

        transaction.on_commit(run)


@transaction.atomic
def apply(*, branch, report: dict) -> dict:
    """Write a checked file into the branch. Refused when the check found any error."""
    if report["_branch_id"] != branch.id:
        raise ValidationError({"file": "This check was made for another branch."})
    if report["summary"]["error"]:
        raise ValidationError({"file": "Fix the rows with errors first.", "report": public(report)})
    kind = report["kind"]
    writer = _Writer(branch.id)
    for key, name in report["_new_categories"].items():
        writer.new_category(name)
    for key, name in report["_new_tags"].items():
        writer.new_tag(name)

    counts = {"created": 0, "updated": 0, "skipped": 0}
    for row in report["_rows"]:
        if row.action == "skip":
            counts["skipped"] += 1
            continue
        data = row.data
        if kind == "categories":
            if row.action == "create":
                writer.new_category(row.name, data["description"], data["sort_order"])
            else:
                _update(row.existing, _filled({"description": data["description"], "sort_order": data["sort_order"]}))
                writer.touched_categories.add(row.existing.id)
        elif kind == "tags":
            fields = {k: data[k] for k in ("description", "icon", "color", "is_active", "display_order")}
            if row.action == "create":
                writer.new_tag(row.name, **fields)
            else:
                _update(row.existing, _filled(fields))
                writer.touched_tags.add(row.existing.id)
        else:
            category = data["category"] or writer.categories[data["category_name"].lower()]
            fields = {k: data[k] for k in ("description", "price", "discount", "preparation_time", "calories",
                                           "is_active", "available", "is_featured")}
            tag_ids = writer.tag_ids(data["tags"])
            if row.action == "create":
                ItemDataAccessLayer.create_item(
                    branch_id=branch.id, category_id=category.id, name=row.name, tag_ids=tag_ids,
                    **_filled(fields),
                )
            else:
                item = row.existing
                _update(item, _filled(fields))
                if data["tags"]:
                    item.tags.set(tag_ids)
                writer.touched_items.add((item.category_id, item.id))
        counts["created" if row.action == "create" else "updated"] += 1
    writer.refresh_caches()
    counts.update(new_categories=len(report["_new_categories"]), new_tags=len(report["_new_tags"]))
    return counts


def _update(instance, fields: dict) -> None:
    if not fields:
        return
    for name, value in fields.items():
        setattr(instance, name, value)
    instance.save(update_fields=[*fields, *(["updated_at"] if hasattr(instance, "updated_at") else [])])


# ── export / template ────────────────────────────────────────────────────────

def _flag_text(value: bool) -> str:
    return "1" if value else "0"


def _rows_for(branch, kind: str) -> list[dict]:
    if kind == "categories":
        return [
            {"name": c.name, "description": c.description, "sort_order": str(c.sort_order)}
            for c in MenuCategory.objects.filter(branch=branch).order_by("sort_order", "name")
        ]
    if kind == "tags":
        return [
            {"name": t.name, "description": t.description, "icon": t.icon, "color": t.color,
             "is_active": _flag_text(t.is_active), "display_order": str(t.display_order)}
            for t in Tag.objects.filter(branch=branch).order_by("display_order", "name")
        ]
    items = (
        MenuItem.objects.filter(branch=branch)
        .select_related("category")
        .prefetch_related("tags")
        .order_by("category__sort_order", "category__name", "name")
    )
    return [
        {
            "category": i.category.name, "name": i.name, "description": i.description,
            "price": str(i.price), "discount": str(i.discount),
            "preparation_time": "" if i.preparation_time is None else str(i.preparation_time),
            "calories": "" if i.calories is None else str(i.calories),
            "is_active": _flag_text(i.is_active), "available": _flag_text(i.available),
            "is_featured": _flag_text(i.is_featured),
            "tags": LIST_SEPARATOR.join(t.name for t in i.tags.all()),
        }
        for i in items
    ]


def export(branch, kind: str) -> bytes:
    kind = _kind(kind)
    return _write_columns(COLUMNS[kind], _rows_for(branch, kind))


def template(kind: str) -> bytes:
    kind = _kind(kind)
    return _write_columns(COLUMNS[kind], EXAMPLES[kind])
