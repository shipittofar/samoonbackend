"""Business categories in tests (seeded by migration 0036)."""
from contextlib import contextmanager

from geo import middleware
from tenants import categories
from tenants.models import BusinessCategory


def category(business_type: str, slug: str) -> BusinessCategory:
    return BusinessCategory.objects.get(business_type__slug=business_type, slug=slug)


def give(owner, business_type: str, *slugs) -> list[int]:
    """Link the categories to a business or branch."""
    ids = [category(business_type, slug).id for slug in slugs]
    categories.set_links(owner, ids)
    return ids


@contextmanager
def translation_language(code: str):
    """As if the request asked for this language."""
    token = middleware._language.set(code)
    try:
        yield
    finally:
        middleware._language.reset(token)
