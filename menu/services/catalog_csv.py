"""Menu library ⇄ CSV: bulk import, export and an example template.

Import is two calls with the same file: ``check`` (dry run) reports every row
as create / update / skip / error with the reason, then ``import`` applies it.
A file with any error is refused as a whole, so nothing is half-imported.

Kinds: ``items``, ``categories``, ``tags``. An items file creates the
categories and tags it names when the library does not have them yet; option
groups must already exist (each has nested options, which do not fit a row).
Names match in any language (a row "Latte" is the library's "لاته" when that
is its English name). Lists inside a cell are separated by ``|``.

Files from Excel work: UTF-8 with or without BOM (or Windows-1256), separated
by commas, semicolons or tabs.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.db import transaction
from rest_framework.exceptions import ValidationError

from menu.models import CatalogCategory, CatalogExtraGroup, CatalogItem, CatalogTag
from tenants.constants.business_type import BusinessType

MAX_BYTES = 2 * 1024 * 1024
MAX_ROWS = 2000
LIST_SEPARATOR = "|"
HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
TRUE = {"1", "true", "yes", "y", "بله", "فعال", "نعم"}
FALSE = {"0", "false", "no", "n", "خیر", "غیرفعال", "لا"}
MAX_PRICE = Decimal("100000000")

COMMON = ["name", "name_en", "name_ar", "description", "description_en", "description_ar", "business_types", "is_active", "sort_order"]
COLUMNS = {
    "categories": COMMON,
    "tags": COMMON + ["icon", "color"],
    "items": ["category"] + COMMON + ["suggested_price", "preparation_time", "calories", "tags", "extra_groups"],
}
REQUIRED = {"categories": ["name"], "tags": ["name"], "items": ["category", "name"]}
MODELS = {"categories": CatalogCategory, "tags": CatalogTag, "items": CatalogItem}

EXAMPLES = {
    "categories": [
        {"name": "نوشیدنی گرم", "name_en": "Hot drinks", "name_ar": "مشروبات ساخنة", "business_types": "cafe|restaurant", "sort_order": "1"},
        {"name": "دسر", "name_en": "Desserts", "business_types": "", "sort_order": "2"},
    ],
    "tags": [
        {"name": "گیاهی", "name_en": "Vegan", "icon": "🌱", "color": "#2ecc71"},
        {"name": "تند", "name_en": "Spicy", "icon": "🌶", "color": "#e74c3c"},
    ],
    "items": [
        {"category": "نوشیدنی گرم", "name": "لاته", "name_en": "Latte", "description": "اسپرسو و شیر",
         "description_en": "Espresso and milk", "suggested_price": "120000", "preparation_time": "5",
         "tags": "گیاهی", "business_types": "cafe"},
        {"category": "دسر", "name": "چیزکیک", "name_en": "Cheesecake", "suggested_price": "150000", "calories": "420"},
    ],
}


def _kind(kind: str) -> str:
    if kind not in COLUMNS:
        raise ValidationError({"kind": "CSV works for items, categories and tags."})
    return kind


# ── reading ──────────────────────────────────────────────────────────────────

def _decode(raw: bytes) -> str:
    if len(raw) > MAX_BYTES:
        raise ValidationError({"file": f"The file is larger than {MAX_BYTES // (1024 * 1024)} MB."})
    for encoding in ("utf-8-sig", "cp1256"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValidationError({"file": "Save the file as CSV UTF-8."})


def _reader(text: str) -> csv.DictReader:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return csv.DictReader(io.StringIO(text), dialect=dialect)


def _header(value: str) -> str:
    return re.sub(r"\s+", "_", (value or "").strip().lower())


# ── cell parsing ─────────────────────────────────────────────────────────────

@dataclass
class Row:
    line: int
    values: dict
    errors: list = field(default_factory=list)
    action: str = "create"
    name: str = ""
    existing: object = None
    data: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)


def _text(row: Row, key: str, limit: int = 255) -> str:
    value = (row.values.get(key) or "").strip()
    if len(value) > limit:
        row.errors.append(f"{key}: too long (max {limit}).")
    return value[:limit]


def _number(row: Row, key: str, *, decimal: bool = False, low=0, high=None):
    value = (row.values.get(key) or "").strip().replace(",", "").replace("٬", "")
    if not value:
        return None
    value = value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    try:
        number = Decimal(value) if decimal else int(value)
    except (InvalidOperation, ValueError):
        row.errors.append(f"{key}: \"{value}\" is not a number.")
        return None
    if number < low or (high is not None and number >= high):
        row.errors.append(f"{key}: out of range.")
        return None
    return number


def _list(row: Row, key: str) -> list[str]:
    return [p.strip() for p in (row.values.get(key) or "").split(LIST_SEPARATOR) if p.strip()]


def _type_words() -> dict[str, str]:
    """What a CSV cell may call a business type: its slug or its name in any language."""
    from tenants.categories import catalog

    words = {str(label).lower(): value for value, label in BusinessType.choices}
    for slug, row in catalog()["types"].items():
        words.update({str(name).lower(): slug for name in row["names"].values()})
    words.update({value: value for value in [*BusinessType.values, *catalog()["types"]]})
    return words


def _business_types(row: Row) -> list[str]:
    types = []
    words = _type_words()
    for part in _list(row, "business_types"):
        value = words.get(part.lower())
        if value is None:
            row.errors.append(f"business_types: unknown type \"{part}\".")
        elif value not in types:
            types.append(value)
    return types


def _bool(row: Row, key: str, default: bool = True) -> bool:
    value = (row.values.get(key) or "").strip().lower()
    if not value:
        return default
    if value in TRUE:
        return True
    if value in FALSE:
        return False
    row.errors.append(f"{key}: use 1 or 0.")
    return default


def _translations(row: Row) -> dict:
    out = {}
    for lang in ("en", "ar"):
        entry = {}
        name = _text(row, f"name_{lang}")
        description = _text(row, f"description_{lang}", 2000)
        if name:
            entry["name"] = name
        if description:
            entry["description"] = description
        if entry:
            out[lang] = entry
    return out


def _names(name: str, translations: dict) -> set[str]:
    names = {name, *(t.get("name", "") for t in translations.values())}
    return {n.strip().lower() for n in names if n and n.strip()}


class _Index:
    """Library entries by every name they have."""

    def __init__(self, entries):
        self.by_name: dict[str, object] = {}
        for entry in entries:
            for n in entry.all_names():
                self.by_name.setdefault(n, entry)

    def find(self, names) -> object | None:
        return next((self.by_name[n] for n in names if n in self.by_name), None)


# ── check ────────────────────────────────────────────────────────────────────

def check(*, kind: str, raw: bytes, on_existing: str = "skip") -> dict:
    """Read and validate the file; nothing is written."""
    kind = _kind(kind)
    if on_existing not in ("skip", "update"):
        raise ValidationError({"on_existing": "Use skip or update."})
    reader = _reader(_decode(raw))
    headers = [_header(h) for h in (reader.fieldnames or [])]
    missing = [c for c in REQUIRED[kind] if c not in headers]
    if missing:
        raise ValidationError({"file": f"Missing column(s): {', '.join(missing)}. Download the template to see the columns."})
    unknown = [h for h in headers if h and h not in COLUMNS[kind]]

    categories = _Index(CatalogCategory.objects.all())
    tags = _Index(CatalogTag.objects.all())
    groups = _Index(CatalogExtraGroup.objects.all())
    own = _Index(MODELS[kind].objects.all()) if kind != "items" else None
    items_by_category: dict = {}
    if kind == "items":
        for item in CatalogItem.objects.all():
            for n in item.all_names():
                items_by_category.setdefault((item.category_id, n), item)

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
        row.name = _text(row, "name")
        if not row.name:
            row.errors.append("name is required.")
        translations = _translations(row)
        data = {
            "name": row.name,
            "description": _text(row, "description", 2000),
            "translations": translations,
            "business_types": _business_types(row),
            "is_active": _bool(row, "is_active"),
            "sort_order": _number(row, "sort_order") or 0,
        }
        names = _names(row.name, translations)
        if kind == "tags":
            icon, color = _text(row, "icon", 16), _text(row, "color", 7)
            if color and not HEX_COLOR.match(color):
                row.errors.append("color: use a value like #2ecc71.")
            data.update(icon=icon, color=color)
        if kind == "items":
            category_name = _text(row, "category")
            if not category_name:
                row.errors.append("category is required.")
            category = categories.find({category_name.lower()}) if category_name else None
            if category is None and category_name:
                new_categories.setdefault(category_name.lower(), category_name)
                row.notes.append(f"new category \"{category_name}\"")
            price = _number(row, "suggested_price", decimal=True, high=MAX_PRICE)
            data.update(
                category=category, category_name=category_name,
                suggested_price=(price if price is not None else Decimal("0")).quantize(Decimal("0.01")),
                preparation_time=_number(row, "preparation_time", high=100000),
                calories=_number(row, "calories", high=100000),
                tags=[], extra_groups=[],
            )
            for tag_name in _list(row, "tags"):
                tag = tags.find({tag_name.lower()})
                if tag is None:
                    new_tags.setdefault(tag_name.lower(), tag_name)
                    row.notes.append(f"new tag \"{tag_name}\"")
                data["tags"].append(tag or tag_name)
            for group_name in _list(row, "extra_groups"):
                group = groups.find({group_name.lower()})
                if group is None:
                    row.errors.append(f"extra_groups: \"{group_name}\" is not in the library (create option groups first).")
                else:
                    data["extra_groups"].append(group)
            existing = None
            if category is not None:
                existing = next((items_by_category[(category.id, n)] for n in names if (category.id, n) in items_by_category), None)
            dup_key = ((category.id if category else category_name.lower()), row.name.lower())
        else:
            existing = own.find(names)
            dup_key = row.name.lower()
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
        "_rows": rows,
        "_new_categories": new_categories,
        "_new_tags": new_tags,
    }


def public(report: dict) -> dict:
    return {k: v for k, v in report.items() if not k.startswith("_")}


# ── import ───────────────────────────────────────────────────────────────────

FIELDS = {
    "categories": ("name", "description", "translations", "business_types", "is_active", "sort_order"),
    "tags": ("name", "description", "translations", "business_types", "is_active", "sort_order", "icon", "color"),
    "items": ("name", "description", "translations", "business_types", "is_active", "sort_order",
              "suggested_price", "preparation_time", "calories"),
}


@transaction.atomic
def apply(*, report: dict, user) -> dict:
    """Write a checked file. Refused when the check found any error."""
    if report["summary"]["error"]:
        raise ValidationError({"file": "Fix the rows with errors first.", "report": public(report)})
    kind = report["kind"]
    model = MODELS[kind]
    created_categories = {
        key: CatalogCategory.objects.create(name=name, created_by=user)
        for key, name in report["_new_categories"].items()
    }
    created_tags = {
        key: CatalogTag.objects.create(name=name, created_by=user)
        for key, name in report["_new_tags"].items()
    }
    counts = {"created": 0, "updated": 0, "skipped": 0}
    for row in report["_rows"]:
        if row.action == "skip":
            counts["skipped"] += 1
            continue
        values = {f: row.data[f] for f in FIELDS[kind]}
        if kind == "items":
            values["category"] = row.data["category"] or created_categories[row.data["category_name"].lower()]
        if row.action == "update":
            entry = row.existing
            for name, value in values.items():
                setattr(entry, name, value)
            entry.save()
            counts["updated"] += 1
        else:
            entry = model.objects.create(created_by=user, **values)
            counts["created"] += 1
        if kind == "items":
            entry.tags.set([t if not isinstance(t, str) else created_tags[t.lower()] for t in row.data["tags"]])
            entry.extra_groups.set(row.data["extra_groups"])
    counts.update(new_categories=len(created_categories), new_tags=len(created_tags))
    return counts


# ── export / template ────────────────────────────────────────────────────────

def _row_for(kind: str, entry) -> dict:
    t = entry.translations or {}
    row = {
        "name": entry.name,
        "name_en": (t.get("en") or {}).get("name", ""),
        "name_ar": (t.get("ar") or {}).get("name", ""),
        "description": entry.description,
        "description_en": (t.get("en") or {}).get("description", ""),
        "description_ar": (t.get("ar") or {}).get("description", ""),
        "business_types": LIST_SEPARATOR.join(entry.business_types or []),
        "is_active": "1" if entry.is_active else "0",
        "sort_order": str(entry.sort_order),
    }
    if kind == "tags":
        row.update(icon=entry.icon, color=entry.color)
    if kind == "items":
        row.update(
            category=entry.category.name,
            suggested_price=str(entry.suggested_price),
            preparation_time="" if entry.preparation_time is None else str(entry.preparation_time),
            calories="" if entry.calories is None else str(entry.calories),
            tags=LIST_SEPARATOR.join(t.name for t in entry.tags.all()),
            extra_groups=LIST_SEPARATOR.join(g.name for g in entry.extra_groups.all()),
        )
    return row


def _write(kind: str, rows: list[dict]) -> bytes:
    return _write_columns(COLUMNS[kind], rows)


def _write_columns(columns: list[str], rows: list[dict]) -> bytes:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore", lineterminator="\r\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({c: row.get(c, "") for c in columns})
    return ("﻿" + out.getvalue()).encode("utf-8")  # BOM: Excel opens it as UTF-8


def export(kind: str) -> bytes:
    kind = _kind(kind)
    qs = MODELS[kind].objects.all()
    if kind == "items":
        qs = qs.select_related("category").prefetch_related("tags", "extra_groups")
    return _write(kind, [_row_for(kind, e) for e in qs])


def template(kind: str) -> bytes:
    kind = _kind(kind)
    return _write(kind, EXAMPLES[kind])
