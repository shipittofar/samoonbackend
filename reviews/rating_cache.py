"""Rating breakdowns of a business or branch, kept in the cache (Redis).

The breakdown (average, total, 5…1 star counts, 90-day average) is read on
public pages and in the review list, and takes four queries over every
published review. It only changes when a review is written, moderated or
deleted, so it is kept until then:

- each business has a version stamp in the cache; every saved or deleted
  review gives it a new stamp (after the transaction commits), so all its
  cached breakdowns (business-wide and per branch) are dropped at once;
- an entry also expires after ``TTL`` seconds, which keeps the 90-day
  average from drifting as days pass.

With Redis down the cache answers nothing (IGNORE_EXCEPTIONS) and every call
works the breakdown out from the database, as before.
"""
from __future__ import annotations

import uuid

from django.core.cache import cache
from django.db import transaction

TTL = 10 * 60
VERSION_KEY = "reviews:rating-version:{tenant}"
ENTRY_KEY = "reviews:breakdown:{tenant}:{branch}:{version}"


def _version(tenant_id) -> str | None:
    key = VERSION_KEY.format(tenant=tenant_id)
    version = cache.get(key)
    if version is None:
        cache.add(key, uuid.uuid4().hex, None)
        version = cache.get(key)
    return version


def forget(tenant_id) -> None:
    """Drop every cached breakdown of the business."""
    if tenant_id:
        cache.set(VERSION_KEY.format(tenant=tenant_id), uuid.uuid4().hex, None)


def forget_on_commit(tenant_id) -> None:
    """Drop now, and again once the change is committed: a page read in
    between would have cached the old numbers."""
    forget(tenant_id)
    transaction.on_commit(lambda: forget(tenant_id))


def breakdown(tenant_id, branch_id=None) -> dict:
    """``services.breakdown`` of the business (or one branch), cached."""
    from reviews import services
    from reviews.models import Review

    version = _version(tenant_id)
    key = ENTRY_KEY.format(tenant=tenant_id, branch=branch_id or "all", version=version) if version else None
    if key:
        hit = cache.get(key)
        if hit is not None:
            return hit
    qs = Review.objects.filter(tenant_id=tenant_id)
    if branch_id:
        qs = qs.filter(branch_id=branch_id)
    value = services.breakdown(qs)
    if key:
        cache.set(key, value, TTL)
    return value
