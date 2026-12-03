"""Platform catalog: what owners are offered, and copying their picks.

Copy, not link: each added entry becomes an ordinary branch row (category,
item, tag, extra group with its extras) that the owner can edit or delete;
the row remembers ``source_catalog_id`` so the same entry is not added twice.
An item brings what it needs along: its category, its tags and its extra
groups are added too when the branch does not have them yet. A row the owner
already made by hand with the same name is reused instead of duplicated.
"""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Max, Q
from rest_framework.exceptions import ValidationError

from menu.authorization.branch_menu import assert_branch_menu_write
from menu.models import (
    CatalogCategory,
    CatalogExtraGroup,
    CatalogItem,
    CatalogTag,
    ExtraGroup,
    MenuCategory,
    MenuItem,
    Tag,
)
from menu.selectors.category_dal import CategoryDataAccessLayer
from menu.selectors.extra_group_dal import ExtraGroupDataAccessLayer
from menu.selectors.item_dal import ExtraDataAccessLayer, ItemDataAccessLayer
from menu.selectors.tag_dal import TagDataAccessLayer
from menu.services.item_bll import MenuItemExtraGroupBusinessLogicLayer

logger = logging.getLogger(__name__)

LANGUAGES = ("fa", "en", "ar")
MAX_IDS = 200
MAX_BRANCHES = 50
MAX_PRICE = Decimal("100000000")

KINDS = {
    "categories": CatalogCategory,
    "items": CatalogItem,
    "tags": CatalogTag,
    "extra-groups": CatalogExtraGroup,
}
# The branch model each kind is copied into.
BRANCH_MODELS = {
    "categories": MenuCategory,
    "items": MenuItem,
    "tags": Tag,
    "extra-groups": ExtraGroup,
}


def normalize_language(value: str | None) -> str:
    code = (value or "").split(",")[0].split("-")[0].strip().lower()
    return code if code in LANGUAGES else "fa"


def catalog_model(kind: str):
    try:
        return KINDS[kind]
    except KeyError:
        raise ValidationError({"kind": f"Unknown kind. Use one of: {', '.join(KINDS)}."})


def _branch_rows(kind: str, branch_id):
    model = BRANCH_MODELS[kind]
    manager = getattr(model, "all_objects", model.objects)
    return manager.filter(branch_id=branch_id)


def with_relations(kind: str, qs):
    if kind == "items":
        return qs.select_related("category", "image_asset", "category__image_asset").prefetch_related(
            "tags__image_asset", "extra_groups"
        )
    return qs


def offered(kind: str, business_types) -> list:
    """Active entries of ``kind`` offered to these business types."""
    qs = with_relations(kind, catalog_model(kind).objects.filter(is_active=True))
    return [entry for entry in qs if entry.offered_to(business_types)]


def suggestions(*, kind: str, branch, language: str, search: str = "") -> list[dict]:
    """What the branch can add, each marked ``already_added`` when the branch
    has it (copied from this entry, or made by hand with the same name)."""
    return describe(kind=kind, entries=offered(kind, branch.tenant.business_types or []), branch=branch,
                    language=language, search=search)


def describe(*, kind: str, entries, branch, language: str, search: str = "") -> list[dict]:
    """Rows for the owner's lists, text in ``language``."""
    language = normalize_language(language)
    rows = _branch_rows(kind, branch.id)
    if kind == "items":
        rows = rows.filter(deleted_at__isnull=True)
    have_sources = set(rows.exclude(source_catalog_id=None).values_list("source_catalog_id", flat=True))
    have_names = {name.strip().lower() for name in rows.values_list("name", flat=True)}
    needle = search.strip().lower()

    result = []
    for entry in entries:
        name, description = entry.localized(language)
        if needle and needle not in name.lower() and needle not in entry.name.lower():
            continue
        row = {
            "id": str(entry.id),
            "name": name,
            "description": description,
            "already_added": entry.id in have_sources or bool(entry.all_names() & have_names),
            "image_url": entry.image_asset.public_url() if getattr(entry, "image_asset", None) else None,
        }
        if kind == "items":
            row.update(
                category=entry.category.localized(language)[0],
                category_id=str(entry.category_id),
                suggested_price=str(entry.suggested_price),
                calories=entry.calories,
                preparation_time=entry.preparation_time,
                tags=[t.localized(language)[0] for t in entry.tags.all() if t.is_active],
                extra_groups=[g.localized(language)[0] for g in entry.extra_groups.all() if g.is_active],
            )
        elif kind == "tags":
            row.update(icon=entry.icon, color=entry.color)
        elif kind == "extra-groups":
            row.update(
                selection_type=entry.selection_type,
                required=entry.required,
                extras=[
                    {"name": _extra_name(extra, language), "price": str(extra.get("price") or "0")}
                    for extra in entry.extras or []
                ],
            )
        result.append(row)
    return result


def _extra_name(extra: dict, language: str) -> str:
    return ((extra.get("translations") or {}).get(language) or {}).get("name") or extra.get("name") or ""


class _Importer:
    """Copies entries into one branch, reusing what the branch already has."""

    def __init__(self, branch, language: str, kind: str, user):
        self.branch_id = branch.id
        self.tenant_id = branch.tenant_id
        self.user = user
        self.language = language
        self.kind = kind  # what the owner picked; only those count as "skipped"
        self.created = {kind: 0 for kind in KINDS}
        self.skipped = {kind: 0 for kind in KINDS}

    def _copy_image(self, row, entry, purpose: str) -> None:
        """Give the new row its own copy of the entry's picture. Optional:
        a failure leaves the row without a picture and is logged."""
        source = getattr(entry, "image_asset", None)
        if source is None:
            return
        from uploads.services.attach import attach_asset_to_instance
        from uploads.services.copy import copy_asset_for_tenant

        try:
            with transaction.atomic():
                asset = copy_asset_for_tenant(
                    source=source, tenant_id=self.tenant_id, user=self.user, purpose=purpose,
                    entity_type=purpose, entity_id=str(row.pk),
                )
                row.refresh_from_db()
                fields = attach_asset_to_instance(
                    instance=row, image_field="image", asset_fk="image_asset", asset=asset, user=self.user,
                    purpose=purpose, tenant_id=self.tenant_id, attached_to_type=purpose, branch_id=self.branch_id,
                )
                row.save(update_fields=fields)
        except Exception:  # noqa: BLE001 — the entry is still added, just without its picture
            logger.warning("catalog image copy failed for %s %s", purpose, row.pk, exc_info=True)

    def _existing(self, kind: str, entry, name: str, **extra_filter):
        rows = _branch_rows(kind, self.branch_id).filter(**extra_filter)
        if kind == "items":
            rows = rows.filter(deleted_at__isnull=True)
        found = rows.filter(source_catalog_id=entry.id).first()
        if found is None:
            same_name = Q()
            for candidate in entry.all_names() | {name.strip().lower()}:
                same_name |= Q(name__iexact=candidate)
            found = rows.filter(same_name).first()
        if found is not None and found.source_catalog_id is None:
            type(found).objects.filter(pk=found.pk).update(source_catalog_id=entry.id)
        return found

    def category(self, entry: CatalogCategory) -> MenuCategory:
        name, description = entry.localized(self.language)
        found = self._existing("categories", entry, name)
        if found is not None:
            if self.kind == "categories":
                self.skipped["categories"] += 1
            return found
        last = MenuCategory.objects.filter(branch_id=self.branch_id).aggregate(m=Max("sort_order"))["m"] or 0
        category = CategoryDataAccessLayer.create_category(
            branch_id=self.branch_id, name=name, description=description, sort_order=last + 1
        )
        MenuCategory.objects.filter(pk=category.pk).update(source_catalog_id=entry.id)
        self._copy_image(category, entry, "menu_category")
        self.created["categories"] += 1
        return category

    def tag(self, entry: CatalogTag) -> Tag:
        name, description = entry.localized(self.language)
        found = self._existing("tags", entry, name)
        if found is not None:
            if self.kind == "tags":
                self.skipped["tags"] += 1
            return found
        tag = TagDataAccessLayer.create_tag(
            self.branch_id, name, description=description, icon=entry.icon, color=entry.color,
            display_order=entry.sort_order,
        )
        Tag.objects.filter(pk=tag.pk).update(source_catalog_id=entry.id)
        self._copy_image(tag, entry, "menu_tag")
        self.created["tags"] += 1
        return tag

    def extra_group(self, entry: CatalogExtraGroup) -> ExtraGroup:
        name, description = entry.localized(self.language)
        found = self._existing("extra-groups", entry, name)
        if found is not None:
            if self.kind == "extra-groups":
                self.skipped["extra-groups"] += 1
            return found
        last = ExtraGroup.objects.filter(branch_id=self.branch_id).aggregate(m=Max("order"))["m"] or 0
        group = ExtraGroupDataAccessLayer.create_extra_group(
            branch_id=self.branch_id, name=name, description=description,
            selection_type=entry.selection_type, required=entry.required,
            min_selection=entry.min_selection, max_selection=entry.max_selection, order=last + 1,
        )
        ExtraGroup.objects.filter(pk=group.pk).update(source_catalog_id=entry.id)
        for order, extra in enumerate(entry.extras or [], start=1):
            ExtraDataAccessLayer.create_extra(
                branch_id=self.branch_id, group_id=group.id, name=_extra_name(extra, self.language),
                price=Decimal(str(extra.get("price") or "0")), order=order,
            )
        self.created["extra-groups"] += 1
        return group

    def item(self, entry: CatalogItem, price: Decimal | None) -> MenuItem | None:
        name, description = entry.localized(self.language)
        category = self.category(entry.category)
        found = self._existing("items", entry, name, category_id=category.id)
        if found is not None:
            self.skipped["items"] += 1
            return None
        tag_ids = [self.tag(t).id for t in entry.tags.all() if t.is_active]
        item = ItemDataAccessLayer.create_item(
            branch_id=self.branch_id, category_id=category.id, name=name, description=description,
            price=price if price is not None else entry.suggested_price,
            calories=entry.calories, preparation_time=entry.preparation_time, tag_ids=tag_ids,
        )
        MenuItem.all_objects.filter(pk=item.pk).update(source_catalog_id=entry.id)
        self._copy_image(item, entry, "menu_item")
        group_ids = [self.extra_group(g).id for g in entry.extra_groups.all() if g.is_active]
        if group_ids:
            MenuItemExtraGroupBusinessLogicLayer.assign_extra_groups_to_item(item.id, self.branch_id, group_ids)
        self.created["items"] += 1
        return item


def _clean_prices(prices) -> dict[str, Decimal]:
    if prices in (None, ""):
        return {}
    if not isinstance(prices, dict):
        raise ValidationError({"prices": "prices must map item id to price."})
    clean = {}
    for key, value in prices.items():
        try:
            price = Decimal(str(value))
        except (InvalidOperation, TypeError):
            raise ValidationError({"prices": f"Price for {key} must be a number."})
        if price < 0 or price >= MAX_PRICE:
            raise ValidationError({"prices": f"Price for {key} is out of range."})
        clean[str(key)] = price.quantize(Decimal("0.01"))
    return clean


@transaction.atomic
def import_selection(
    *, user, branch_id, kind: str, ids, branch_ids=None, prices=None, language="fa", check_business_type=True
) -> dict:
    """Copy the chosen entries into the branch (and any other ``branch_ids``
    the user may edit). Returns created / skipped counts per kind."""
    model = catalog_model(kind)
    ids = [str(i) for i in (ids or [])]
    if not ids:
        raise ValidationError({"ids": "Choose at least one."})
    if len(ids) > MAX_IDS:
        raise ValidationError({"ids": f"At most {MAX_IDS} at a time."})
    targets = list(dict.fromkeys([str(branch_id), *[str(b) for b in (branch_ids or [])]]))
    if len(targets) > MAX_BRANCHES:
        raise ValidationError({"branch_ids": f"At most {MAX_BRANCHES} branches at a time."})
    branches = [assert_branch_menu_write(user, target) for target in targets]

    qs = with_relations(kind, model.objects.filter(pk__in=ids, is_active=True))
    entries = {str(e.id): e for e in qs}
    missing = [i for i in ids if i not in entries]
    if missing:
        raise ValidationError({"ids": "Some choices are no longer available; reload the list."})
    price_map = _clean_prices(prices)
    language = normalize_language(language)

    created = {k: 0 for k in KINDS}
    skipped = {k: 0 for k in KINDS}
    for branch in branches:
        offered_types = branch.tenant.business_types or []
        importer = _Importer(branch, language, kind, user)
        for entry_id in ids:
            entry = entries[entry_id]
            if check_business_type and not entry.offered_to(offered_types):
                raise ValidationError({"ids": f"'{entry.name}' is not offered to this kind of business."})
            if kind == "items":
                importer.item(entry, price_map.get(entry_id))
            elif kind == "categories":
                importer.category(entry)
            elif kind == "tags":
                importer.tag(entry)
            else:
                importer.extra_group(entry)
        for k in KINDS:
            created[k] += importer.created[k]
            skipped[k] += importer.skipped[k]
    return {"branches": len(branches), "created": created, "skipped": skipped}
