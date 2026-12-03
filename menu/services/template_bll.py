"""Ready-made menus: sets of menu-library items, applied step by step.

The owner sees each menu as sections (library categories) with items, each
marked ``already_added`` for the branch; they tick what they want, may change
prices, and add it to one or more branches. Adding is the menu library's own
copy (catalog_bll.import_selection): categories, tags, option groups and
pictures come along, rows the branch already has are reused, nothing stays
linked to the template.
"""
from __future__ import annotations

from rest_framework.exceptions import ValidationError

from menu.models import MenuTemplate
from menu.services import catalog_bll


def templates_for_tenant(tenant):
    """Active templates for the tenant's business types (all active ones when
    the tenant has not chosen a type yet)."""
    qs = MenuTemplate.objects.filter(is_active=True)
    types = [t for t in (tenant.business_types or []) if t]
    if types:
        qs = qs.filter(business_type__in=types)
    return qs


def _active_items(template: MenuTemplate) -> list:
    qs = catalog_bll.with_relations("items", template.catalog_items.filter(is_active=True, category__is_active=True))
    return sorted(qs, key=lambda i: (i.category.sort_order, i.category.name, i.sort_order, i.name))


def preview(*, template: MenuTemplate, branch, language: str) -> dict:
    """The template as the owner sees it: sections with items, in their language."""
    items = _active_items(template)
    rows = catalog_bll.describe(kind="items", entries=items, branch=branch, language=language)
    sections: dict[str, dict] = {}
    for item, row in zip(items, rows):
        section = sections.setdefault(str(item.category_id), {
            "id": str(item.category_id),
            "name": row["category"],
            "items": [],
        })
        section["items"].append(row)
    return {
        "id": str(template.id),
        "name": template.name,
        "description": template.description,
        "business_type": template.business_type,
        "item_count": len(items),
        "new_item_count": sum(1 for r in rows if not r["already_added"]),
        "categories": list(sections.values()),
    }


def apply(*, template: MenuTemplate, user, branch_id, item_ids=None, branch_ids=None, prices=None, language="fa") -> dict:
    """Add the chosen items (default: all of them) to the branch(es)."""
    if not template.is_active and not user.is_superuser:
        raise ValidationError({"template": "This ready-made menu is not available."})
    available = {str(i.id) for i in _active_items(template)}
    chosen = [str(i) for i in item_ids] if item_ids else sorted(available)
    if not chosen:
        raise ValidationError({"item_ids": "This ready-made menu has no items yet."})
    outside = [i for i in chosen if i not in available]
    if outside:
        raise ValidationError({"item_ids": "Some items are not part of this ready-made menu; reload it."})
    return catalog_bll.import_selection(
        user=user, branch_id=branch_id, kind="items", ids=chosen, branch_ids=branch_ids, prices=prices,
        language=language, check_business_type=False,
    )
