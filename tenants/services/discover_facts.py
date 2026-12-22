"""What the Discover page says about a business, worked out by the system.

Nobody types these in. They come from the business's other data and from what
all its public branches did together:

- tags        the categories the business chose, then its biggest menu categories
- priceLevel  1-4: average menu price next to businesses of the same type
- popular     among the busiest businesses of the last 30 days
              (orders + reservations + appointments)
- featured    high rating from enough real reviews
- isNew       joined in the last 60 days

Every value depends on the other businesses too, so all are worked out
together, every hour (tenants.tasks.refresh_discover_facts) and whenever a
business has none yet, and kept in the cache, one entry per business.
"""
from __future__ import annotations

import math
import time
from collections import Counter, defaultdict
from datetime import timedelta

from django.core.cache import cache
from django.db.models import Avg, Count, Sum
from django.utils import timezone

KEYS = ("tags", "priceLevel", "featured", "popular", "isNew")

CACHE_KEY = "discover:facts:v2:{tenant}"
# Longer than the hourly refresh, so a late run does not empty the cache.
TTL = 3 * 60 * 60
# Without a working cache one answer is reused this long inside the process.
LOCAL_TTL = 60

ACTIVITY_DAYS = 30
NEW_DAYS = 60
MAX_TAGS = 8
# Menu categories only fill up a short list of specialities.
FILL_TAGS_TO = 5
# Fewer businesses of one type than this: no price comparison.
MIN_PRICE_PEERS = 4
POPULAR_SHARE = 0.2
POPULAR_MIN_ACTIVITY = 20
FEATURED_MIN_RATING = 4.5
FEATURED_MIN_REVIEWS = 10

_local: tuple[float, dict] = (0.0, {})


def _fold(name: str) -> str:
    return name.strip().casefold()


def _price_levels(prices: dict, kinds: dict) -> dict:
    """Quarter of the same-type businesses each average price falls in."""
    groups = defaultdict(list)
    for tenant_id, price in prices.items():
        groups[kinds.get(tenant_id)].append((tenant_id, price))
    levels = {}
    for group in groups.values():
        if len(group) < MIN_PRICE_PEERS:
            continue
        for tenant_id, price in group:
            cheaper = sum(1 for _, other in group if other < price)
            equal = sum(1 for _, other in group if other == price)
            place = (cheaper + equal / 2) / len(group)
            levels[tenant_id] = min(4, max(1, math.ceil(place * 4)))
    return levels


def _average_prices(branches: dict) -> dict:
    """Average menu price per business, in one currency."""
    from currencies.services import base_code, table
    from menu.models import MenuItem

    rates = {code: float(info.rate) for code, info in table().items() if info.rate}
    base = base_code()
    total, count = defaultdict(float), Counter()
    rows = (
        MenuItem.objects.filter(branch_id__in=branches, is_active=True, category__is_active=True, available=True, price__gt=0)
        .order_by().values("branch_id").annotate(average=Avg("price"), n=Count("id"))
    )
    for row in rows:
        tenant_id, currency = branches[row["branch_id"]]
        rate = rates.get(currency or base, 1.0 if (currency or base) == base else None)
        if rate is None:
            continue
        total[tenant_id] += float(row["average"]) * rate * row["n"]
        count[tenant_id] += row["n"]
    return {tenant_id: total[tenant_id] / n for tenant_id, n in count.items()}


def _activity(branches: dict) -> Counter:
    """Orders, reservations and appointments of all branches together."""
    from analytics.models import BranchDayStats
    from appointments.models import Appointment, AppointmentStatus
    from reservations.models import Reservation, ReservationStatus

    since = timezone.now() - timedelta(days=ACTIVITY_DAYS)
    done = Counter()
    for row in (
        BranchDayStats.objects.filter(branch_id__in=branches, day__gte=since.date())
        .order_by().values("branch_id").annotate(n=Sum("orders"))
    ):
        done[branches[row["branch_id"]][0]] += row["n"] or 0
    for model, dropped in (
        (Reservation, (ReservationStatus.CANCELLED, ReservationStatus.NO_SHOW)),
        (Appointment, (AppointmentStatus.CANCELLED, AppointmentStatus.NO_SHOW)),
    ):
        for row in (
            model.objects.filter(branch_id__in=branches, created_at__gte=since).exclude(status__in=dropped)
            .order_by().values("branch_id").annotate(n=Count("id"))
        ):
            done[branches[row["branch_id"]][0]] += row["n"]
    return done


def _menu_names(branches: dict) -> dict:
    """The biggest menu categories of each business, by number of items."""
    from menu.models import MenuItem

    categories = defaultdict(Counter)
    for row in (
        MenuItem.objects.filter(branch_id__in=branches, is_active=True, category__is_active=True, available=True)
        .order_by().values("branch_id", "category__name").annotate(n=Count("id"))
    ):
        categories[branches[row["branch_id"]][0]][row["category__name"]] += row["n"]

    return {
        # A few spare ones: some may repeat a chosen category.
        tenant_id: [str(name) for name, _ in counts.most_common(FILL_TAGS_TO + MAX_TAGS) if name]
        for tenant_id, counts in categories.items()
    }


def _chosen(branches: dict) -> dict:
    """Category ids each business shows, the ones of most branches first."""
    from tenants.models import BranchCategory, TenantCategory

    of_tenant, of_branch = defaultdict(list), defaultdict(list)
    for tenant_id, category_id in TenantCategory.objects.order_by("id").values_list("tenant_id", "category_id"):
        of_tenant[tenant_id].append(category_id)
    for branch_id, category_id in (
        BranchCategory.objects.filter(branch_id__in=branches).order_by("id").values_list("branch_id", "category_id")
    ):
        of_branch[branch_id].append(category_id)
    counts = {tenant_id: Counter(ids) for tenant_id, ids in of_tenant.items()}
    for branch_id, (tenant_id, _) in branches.items():
        counts.setdefault(tenant_id, Counter()).update(of_branch.get(branch_id) or of_tenant.get(tenant_id, []))
    return {tenant_id: [i for i, _ in counter.most_common(MAX_TAGS)] for tenant_id, counter in counts.items()}


def _tags(category_ids: list, menu_names: list) -> list[str]:
    """Named in the request's language, so not kept in the cache."""
    from tenants.categories import items

    names = {item["id"]: item["name"] for item in items(category_ids)}
    chosen = [names[i] for i in category_ids if i in names]
    tags, seen = [], set()
    for source, limit in ((chosen, MAX_TAGS), (menu_names, FILL_TAGS_TO)):
        for name in source:
            tag = name.strip()
            if len(tags) >= limit:
                break
            if tag and _fold(tag) not in seen:
                seen.add(_fold(tag))
                tags.append(tag)
    return tags


def compute() -> dict:
    """The facts of every business: {str(tenant id): {...}}."""
    from reviews.models import Review, ReviewStatus
    from tenants.models import Branch, BranchStatus, Tenant
    from tenants.selectors.tenant_availability import PUBLIC_TENANT_FILTER

    tenants = {
        row["id"]: row for row in Tenant.objects.order_by().values("id", "business_types", "created_at")
    }
    # Only businesses customers can see are compared with each other.
    public = set(Tenant.objects.filter(**PUBLIC_TENANT_FILTER).values_list("id", flat=True))

    branches: dict = {}
    for row in Branch.objects.filter(
        status=BranchStatus.ACTIVE, is_active=True, marketplace_visible=True
    ).order_by("-is_default", "name").values("id", "tenant_id", "currency"):
        branches[row["id"]] = (row["tenant_id"], row["currency"])

    chosen, menu_names = _chosen(branches), _menu_names(branches)
    kinds = {tenant_id: (row["business_types"] or [None])[0] for tenant_id, row in tenants.items()}
    levels = _price_levels(
        {tenant_id: price for tenant_id, price in _average_prices(branches).items() if tenant_id in public}, kinds
    )
    busy = sorted(
        ((n, str(tenant_id)) for tenant_id, n in _activity(branches).items()
         if tenant_id in public and n >= POPULAR_MIN_ACTIVITY),
        reverse=True,
    )
    popular = {tenant_id for _, tenant_id in busy[: math.ceil(len(public) * POPULAR_SHARE)]}
    featured = {
        row["tenant_id"]
        for row in Review.objects.filter(status=ReviewStatus.PUBLISHED)
        .order_by().values("tenant_id").annotate(average=Avg("rating"), n=Count("id"))
        if row["n"] >= FEATURED_MIN_REVIEWS and row["average"] >= FEATURED_MIN_RATING
    }
    new_since = timezone.now() - timedelta(days=NEW_DAYS)

    facts = {}
    for tenant_id, row in tenants.items():
        entry = {
            "category_ids": chosen.get(tenant_id, []),
            "menu_names": menu_names.get(tenant_id, []),
            "featured": tenant_id in featured,
            "popular": str(tenant_id) in popular,
            "isNew": row["created_at"] >= new_since,
        }
        if tenant_id in levels:
            entry["priceLevel"] = levels[tenant_id]
        facts[str(tenant_id)] = entry
    return facts


def refresh() -> dict:
    """Work everything out again and keep it."""
    global _local
    facts = compute()
    cache.set_many({CACHE_KEY.format(tenant=key): value for key, value in facts.items()}, TTL)
    _local = (time.monotonic(), facts)
    return facts


def facts_of(tenant_id) -> dict:
    facts = dict(_stored(tenant_id))
    if facts:
        facts["tags"] = _tags(facts.pop("category_ids", []), facts.pop("menu_names", []))
    return facts


def _stored(tenant_id) -> dict:
    hit = cache.get(CACHE_KEY.format(tenant=tenant_id))
    if hit is not None:
        return hit
    stamp, facts = _local
    key = str(tenant_id)
    if key not in facts or time.monotonic() - stamp > LOCAL_TTL:
        facts = refresh()
    return facts.get(key, {})


def with_discover_facts(marketplace: dict | None, tenant_id) -> dict:
    """Listing data with the system's values in place of any typed-in ones."""
    out = {key: value for key, value in (marketplace or {}).items() if key not in KEYS}
    out.update(facts_of(tenant_id))
    return out
