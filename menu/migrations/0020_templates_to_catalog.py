"""Turn the old self-contained ready-made menus into menu-library entries.

Each category of a template's ``content`` becomes (or reuses, by its name in
any language) a library category, each item a library item in it; the template then lists
those items. Entries made here are offered to the template's business type.
``content`` is left as it was.
"""
from decimal import Decimal, InvalidOperation

from django.db import migrations


def _int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _price(value):
    try:
        price = Decimal(str(value if value not in (None, "") else "0"))
    except (InvalidOperation, ValueError):
        return Decimal("0")
    return price if Decimal("0") <= price < Decimal("100000000") else Decimal("0")


def _names(entry):
    names = {entry.name}
    names.update((t or {}).get("name") or "" for t in (entry.translations or {}).values())
    return {n.strip().lower() for n in names if n and n.strip()}


def _find(queryset, name):
    """An existing entry with this name in any of its languages."""
    wanted = name.strip().lower()
    return next((entry for entry in queryset if wanted in _names(entry)), None)


def _offer_to(entry, business_type):
    types = list(entry.business_types or [])
    if types and business_type not in types:
        entry.business_types = types + [business_type]
        entry.save(update_fields=["business_types"])


def forwards(apps, schema_editor):
    MenuTemplate = apps.get_model("menu", "MenuTemplate")
    CatalogCategory = apps.get_model("menu", "CatalogCategory")
    CatalogItem = apps.get_model("menu", "CatalogItem")

    for template in MenuTemplate.objects.all():
        content = template.content if isinstance(template.content, dict) else {}
        business_type = template.business_type
        for c_index, category_data in enumerate(content.get("categories") or [], start=1):
            if not isinstance(category_data, dict):
                continue
            name = str(category_data.get("name") or "").strip()[:255]
            if not name:
                continue
            category = _find(CatalogCategory.objects.all(), name)
            if category is None:
                category = CatalogCategory.objects.create(
                    name=name, description=str(category_data.get("description") or ""),
                    business_types=[business_type], sort_order=c_index, created_by_id=template.created_by_id,
                )
            else:
                _offer_to(category, business_type)
            for i_index, item_data in enumerate(category_data.get("items") or [], start=1):
                if not isinstance(item_data, dict):
                    continue
                item_name = str(item_data.get("name") or "").strip()[:255]
                if not item_name:
                    continue
                item = _find(CatalogItem.objects.filter(category=category), item_name)
                if item is None:
                    item = CatalogItem.objects.create(
                        category=category, name=item_name,
                        description=str(item_data.get("description") or ""),
                        suggested_price=_price(item_data.get("price")),
                        preparation_time=_int(item_data.get("preparation_time")),
                        calories=_int(item_data.get("calories")),
                        business_types=[business_type], sort_order=i_index,
                        created_by_id=template.created_by_id,
                    )
                else:
                    _offer_to(item, business_type)
                template.catalog_items.add(item)


class Migration(migrations.Migration):
    dependencies = [("menu", "0019_template_catalog_items")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
