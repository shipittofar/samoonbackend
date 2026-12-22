"""Seed the business types with their categories, and move the old cuisines there.

Nothing is deleted: ``Branch.cuisines`` keeps its text as a record. Each text
is matched, in any language, to a category of the business's own type(s).
Text without a match becomes a category of its first type that is turned off:
the business still shows it, nobody can newly choose it, and a superuser can
turn it on, rename it or merge it into another.

A business gets all categories of its branches. A branch keeps its own list
only when that differs; branches without cuisines follow the business.
"""
import importlib

from django.db import migrations
from django.utils.text import slugify

data = importlib.import_module("tenants.migrations._business_categories_data")


def _fold(text):
    return "".join(ch for ch in str(text).casefold() if ch.isalnum())


def _slug(text, taken, fallback):
    base = slugify(str(text).replace("'", ""))[:58].strip("-") or fallback
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def seed(BusinessTypeRecord, BusinessCategory):
    for order, (slug, (names, label, icon, categories)) in enumerate(data.TYPES.items()):
        record, _ = BusinessTypeRecord.objects.get_or_create(
            slug=slug,
            defaults={"names": data.names(names), "category_labels": data.names(label), "icon": icon,
                      "sort_order": order},
        )
        taken = set()
        for position, triple in enumerate(categories):
            category = _slug(triple[0], taken, f"category-{position + 1}")
            taken.add(category)
            BusinessCategory.objects.get_or_create(
                business_type=record, slug=category,
                defaults={"names": data.names(triple), "sort_order": position},
            )


def _known_names():
    """Names in all languages for texts of the old list, by folded text."""
    known = {}
    for triple in [*data.TYPES["restaurant"][3], *data.OLD_NAMES.values()]:
        for text in triple:
            known.setdefault(_fold(text), data.names(triple))
    return known


def move_cuisines(apps):
    BusinessTypeRecord = apps.get_model("tenants", "BusinessTypeRecord")
    BusinessCategory = apps.get_model("tenants", "BusinessCategory")
    TenantCategory = apps.get_model("tenants", "TenantCategory")
    BranchCategory = apps.get_model("tenants", "BranchCategory")
    Branch = apps.get_model("tenants", "Branch")

    types = {t.slug: t for t in BusinessTypeRecord.objects.all()}
    lookup = {slug: {} for slug in types}
    slugs = {slug: set() for slug in types}
    for category in BusinessCategory.objects.select_related("business_type").order_by("sort_order"):
        slug = category.business_type.slug
        slugs[slug].add(category.slug)
        for text in [category.slug, *category.names.values()]:
            lookup[slug].setdefault(_fold(text), category)
    known = _known_names()

    def category_of(text, business_types):
        folded = _fold(text)
        for slug in business_types:
            if folded in lookup[slug]:
                return lookup[slug][folded]
        slug = business_types[0]
        text = text.strip()[:80]
        names = known.get(folded) or {"fa" if any("\u0600" <= ch <= "\u06ff" for ch in text) else "en": text}
        position = len(slugs[slug])
        category = BusinessCategory.objects.create(
            business_type=types[slug], names=names, is_active=False, sort_order=position,
            slug=_slug(names.get("en", ""), slugs[slug], f"category-{position + 1}"),
        )
        slugs[slug].add(category.slug)
        for name in [text, *names.values()]:
            lookup[slug].setdefault(_fold(name), category)
        return category

    by_tenant = {}
    rows = Branch.objects.exclude(cuisines=[]).order_by("tenant_id", "-is_default", "created_at", "id")
    for branch_id, tenant_id, cuisines, business_types in rows.values_list(
        "id", "tenant_id", "cuisines", "tenant__business_types"
    ):
        texts = [c for c in cuisines if isinstance(c, str) and _fold(c)] if isinstance(cuisines, list) else []
        # Cuisines were for food places; a business without a type is read as one.
        business_types = [t for t in business_types or [] if t in types] or ["restaurant"]
        ids = list(dict.fromkeys(category_of(text, business_types).id for text in texts))
        if ids:
            by_tenant.setdefault(tenant_id, []).append((branch_id, ids))

    tenant_links, branch_links = [], []
    for tenant_id, branches in by_tenant.items():
        union = list(dict.fromkeys(i for _, ids in branches for i in ids))
        tenant_links += [TenantCategory(tenant_id=tenant_id, category_id=i) for i in union]
        for branch_id, ids in branches:
            if set(ids) != set(union):
                branch_links += [BranchCategory(branch_id=branch_id, category_id=i) for i in ids]
    TenantCategory.objects.bulk_create(tenant_links, batch_size=500, ignore_conflicts=True)
    BranchCategory.objects.bulk_create(branch_links, batch_size=500, ignore_conflicts=True)


def forwards(apps, schema_editor):
    seed(apps.get_model("tenants", "BusinessTypeRecord"), apps.get_model("tenants", "BusinessCategory"))
    move_cuisines(apps)


class Migration(migrations.Migration):
    dependencies = [("tenants", "0035_business_categories")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
